"""Streamlit page renderers for the local ratebook dashboard."""
from __future__ import annotations

import json
from io import BytesIO

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

from ratebook_dashboard.config import DATABASE_PATH, PAGE_SIZE
from ratebook_dashboard.db import all_rows, connect, overview
from ratebook_dashboard.insights import compare_books, data_quality, key_findings, overview_data, table_complexity
from ratebook_dashboard.llm import cached_explanation, explain_stream


@st.cache_data(ttl=60, show_spinner=False)
def _cached_overview(db_path: str):
    with connect(db_path) as conn:
        return overview_data(conn)


def _export_buttons(frame: pd.DataFrame, stem: str, key: str):
    if frame.empty:
        return
    csv_bytes = frame.to_csv(index=False).encode("utf-8-sig")
    excel_buffer = BytesIO()
    try:
        frame.to_excel(excel_buffer, index=False, engine="openpyxl")
    except (ImportError, ValueError):
        excel_buffer = None
    csv_col, excel_col = st.columns(2)
    csv_col.download_button("Download CSV", csv_bytes, f"{stem}.csv", "text/csv", key=f"{key}_csv")
    if excel_buffer is not None:
        excel_col.download_button("Download Excel", excel_buffer.getvalue(), f"{stem}.xlsx",
                                  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                  key=f"{key}_xlsx")


def _json(value, fallback=None):
    try:
        return json.loads(value or "null")
    except (TypeError, ValueError):
        return fallback


def _findings(conn):
    facts = key_findings(conn, 8)
    with st.container(border=True):
        st.markdown("**Key findings · calculated from parsed data**")
        if facts:
            st.markdown("  \n".join(f"• {fact}" for fact in facts))
        else:
            st.caption("Scan a ratebook folder to calculate findings.")


def _book_options(conn):
    return [dict(row) for row in conn.execute("SELECT id,name,file_name,version,state,line_of_business FROM ratebooks ORDER BY name,file_name")]


def _explain(conn, entity_type, entity_key, summary):
    key = f"explain_{entity_type}_{entity_key}"
    cached = cached_explanation(conn, entity_type, entity_key, summary)
    if cached:
        st.markdown(cached)
        return
    if st.button("✧ Explain with Ollama", key=key):
        with st.spinner("Generating a short explanation from this item’s summary…"):
            response = st.write_stream(explain_stream(conn, entity_type, entity_key, summary))
        if response:
            st.session_state[f"{key}_response"] = response
    elif st.session_state.get(f"{key}_response"):
        st.markdown(st.session_state[f"{key}_response"])


def _table_summary(conn, table_id):
    row = conn.execute("""SELECT t.id,t.code,t.name,t.description,t.row_count,t.based_on,t.dimensions_json,
        t.factors_json,b.name ratebook,b.file_name,b.state,b.line_of_business,b.policy_line,b.version,b.status,
        b.effective_date,b.expiration_date FROM rate_tables t JOIN ratebooks b ON b.id=t.ratebook_id WHERE t.id=?""",
        (table_id,)).fetchone()
    if not row:
        return None
    data = dict(row)
    data["dimensions"] = _json(data.pop("dimensions_json"), {})
    data["factors"] = _json(data.pop("factors_json"), [])
    return data


def render_overview():
    st.title("Ratebook Overview")
    st.caption("A parsed, deterministic view of the ratebook library. Values come from XML; no LLM is used for these metrics.")
    with connect() as conn:
        _findings(conn)
        data = _cached_overview(str(DATABASE_PATH))
        summary = data["summary"]
        cols = st.columns(6)
        for col, label, key in zip(cols, ["Ratebooks", "Rate tables", "Routines", "Factors", "States", "Table rows"],
                                   ["ratebooks", "rate_tables", "routines", "factors", "states", "total_rows"]):
            col.metric(label, f"{summary.get(key, 0):,}")
        st.subheader("Library coverage")
        left, right = st.columns(2)
        with left:
            st.markdown("**Tables per ratebook**")
            if data["tables_per_book"]:
                frame = pd.DataFrame(data["tables_per_book"])
                st.plotly_chart(px.bar(frame, x="name", y="tables", color="state", hover_data=["file_name"],
                                       labels={"name": "Ratebook", "tables": "Rate tables"}), use_container_width=True)
                _export_buttons(frame, "tables_per_ratebook", "overview_books")
            else:
                st.info("No parsed ratebooks yet. Use Re-scan folder in the sidebar.")
        with right:
            st.markdown("**Tables per line of business**")
            if data["tables_per_lob"]:
                lob_frame = pd.DataFrame(data["tables_per_lob"])
                st.plotly_chart(px.bar(lob_frame, x="line_of_business", y="tables",
                                       color="books", hover_data=["books"], labels={"line_of_business": "Line of business"}),
                                use_container_width=True)
                _export_buttons(lob_frame, "tables_per_line_of_business", "overview_lob")
            else:
                st.info("Line of business has not been parsed from the current XML files.")
        st.markdown("**Effective-date coverage**")
        coverage = data["effective_coverage"]
        if coverage:
            timeline = pd.DataFrame(coverage)
            timeline["start"] = pd.to_datetime(timeline["effective_date"], errors="coerce")
            timeline["end"] = pd.to_datetime(timeline["expiration_date"], errors="coerce").fillna(timeline["start"] + pd.Timedelta(days=365))
            timeline = timeline.dropna(subset=["start"])
            if not timeline.empty:
                fig = px.timeline(timeline, x_start="start", x_end="end", y="name", color="status",
                                  hover_data=["state", "line_of_business", "file_name"])
                fig.update_yaxes(autorange="reversed", title="Ratebook")
                st.plotly_chart(fig, use_container_width=True)
                _export_buttons(timeline, "effective_date_coverage", "overview_dates")
        else:
            st.info("No effective dates were found in RateBook metadata.")


def render_rate_tables():
    st.title("Rate Tables")
    with connect() as conn:
        _findings(conn)
        books = _book_options(conn)
        if not books:
            st.info("No rate tables yet. Choose the XML folder and use Re-scan folder.")
            return
        book_filter = st.selectbox("Ratebook filter", ["All ratebooks", *[item["id"] for item in books]],
                                   format_func=lambda value: "All ratebooks" if value == "All ratebooks" else next(x["name"] for x in books if x["id"] == value))
        state_values = [row[0] for row in conn.execute("SELECT DISTINCT state FROM ratebooks WHERE state!='' ORDER BY state")]
        states = st.multiselect("State / jurisdiction", state_values)
        lob_values = [row[0] for row in conn.execute("SELECT DISTINCT coalesce(NULLIF(line_of_business,''),NULLIF(policy_line,'')) FROM ratebooks WHERE line_of_business!='' OR policy_line!='' ORDER BY 1")]
        lobs = st.multiselect("Line of business", lob_values)
        query = st.text_input("Search table name, code, or description")
        sql = """SELECT t.id,t.code,t.name,t.description,t.row_count,b.name ratebook,b.state,
            coalesce(nullif(b.line_of_business,''),b.policy_line) line_of_business
            FROM rate_tables t JOIN ratebooks b ON b.id=t.ratebook_id WHERE 1=1"""
        params = []
        if book_filter != "All ratebooks":
            sql += " AND b.id=?"; params.append(book_filter)
        if states:
            sql += " AND b.state IN (" + ",".join("?" for _ in states) + ")"; params.extend(states)
        if lobs:
            sql += " AND coalesce(nullif(b.line_of_business,''),b.policy_line) IN (" + ",".join("?" for _ in lobs) + ")"; params.extend(lobs)
        if query:
            sql += " AND (t.name LIKE ? OR t.code LIKE ? OR t.description LIKE ?)"; params.extend([f"%{query}%"] * 3)
        sql += " ORDER BY b.name,t.name LIMIT 5000"
        tables = [dict(row) for row in conn.execute(sql, params)]
        if not tables:
            st.info("No tables match those filters.")
            return
        st.caption(f"{len(tables):,} matching tables")
        st.dataframe(pd.DataFrame(tables)[["ratebook", "state", "line_of_business", "code", "name", "row_count", "description"]],
                     hide_index=True, use_container_width=True, height=230)
        _export_buttons(pd.DataFrame(tables), "rate_tables", "rate_table_list")
        selected_id = st.selectbox("Inspect a rate table", [item["id"] for item in tables],
                                   format_func=lambda value: next(f"{item['ratebook']} · {item['code'] or item['name']} ({item['row_count']:,} rows)" for item in tables if item["id"] == value))
        table = _table_summary(conn, selected_id)
        st.subheader(table["name"] or table["code"])
        st.caption(f"{table['ratebook']} · {table['file_name']} · {table['status']} · {table['state'] or 'State unspecified'} · effective {table['effective_date'] or 'unspecified'}")
        st.write(table["description"] or "No table description is present in the XML.")
        dimensions = table["dimensions"].get("columns", [])
        factors = table["factors"]
        st.markdown("**Dimensions / match operations**")
        st.dataframe(pd.DataFrame(dimensions), hide_index=True, use_container_width=True)
        st.markdown("**Factor columns**")
        st.dataframe(pd.DataFrame(factors), hide_index=True, use_container_width=True)
        stats = [dict(row) for row in conn.execute("SELECT name,data_type,min_value,max_value,mean_value,stddev,value_count FROM factors WHERE table_id=? AND role='factor' ORDER BY name", (selected_id,))]
        if stats:
            st.markdown("**Value ranges**")
            st.dataframe(pd.DataFrame(stats), hide_index=True, use_container_width=True)
            numeric = [item for item in stats if item["value_count"] and item["mean_value"] is not None]
            if numeric:
                factor_name = st.selectbox("Factor distribution", [item["name"] for item in numeric], key=f"dist_{selected_id}")
                factor_values = []
                cursor = conn.execute("SELECT factor_values_json FROM table_rows WHERE table_id=? ORDER BY row_index", (selected_id,))
                for batch_start in range(0, table["row_count"], 5000):
                    batch = cursor.fetchmany(5000)
                    if not batch:
                        break
                    for row in batch:
                        value = (_json(row[0], {}) or {}).get(factor_name)
                        if isinstance(value, (int, float)):
                            factor_values.append(value)
                if factor_values:
                    st.plotly_chart(px.histogram(pd.DataFrame({factor_name: factor_values}), x=factor_name, nbins=40,
                                                 title=f"{factor_name} · {len(factor_values):,} numeric values"), use_container_width=True)
        if dimensions and factors and table["row_count"]:
            first_dim = dimensions[0]["name"]
            second_dim = dimensions[1]["name"] if len(dimensions) > 1 else None
            first_factor = factors[0]["name"]
            pivot_rows = []
            for row in conn.execute("SELECT dimensions_json,factor_values_json FROM table_rows WHERE table_id=? ORDER BY row_index LIMIT 2500", (selected_id,)):
                d, f = _json(row[0], {}) or {}, _json(row[1], {}) or {}
                pivot_rows.append({first_dim: d.get(first_dim), second_dim or "row": d.get(second_dim) if second_dim else len(pivot_rows), first_factor: f.get(first_factor)})
            pivot = pd.DataFrame(pivot_rows)
            if second_dim and not pivot.empty and pivot[first_factor].map(lambda value:isinstance(value,(int,float))).any():
                heat = pivot.pivot_table(index=first_dim, columns=second_dim, values=first_factor, aggfunc="mean")
                st.markdown(f"**{first_factor} heatmap · up to 2,500 rows**")
                st.plotly_chart(px.imshow(heat, aspect="auto", labels={"color": first_factor}), use_container_width=True)
        st.markdown("**Rate table rows**")
        page = st.number_input("Grid page", min_value=1, max_value=max(1, (table["row_count"] + PAGE_SIZE - 1)//PAGE_SIZE), value=1, step=1, key=f"rowpage_{selected_id}")
        offset = (page - 1) * PAGE_SIZE
        grid_rows = []
        for row in conn.execute("SELECT row_index,dimensions_json,factor_values_json FROM table_rows WHERE table_id=? ORDER BY row_index LIMIT ? OFFSET ?", (selected_id, PAGE_SIZE, offset)):
            grid_rows.append({"row": row[0], **(_json(row[1], {}) or {}), **(_json(row[2], {}) or {})})
        st.dataframe(pd.DataFrame(grid_rows), hide_index=True, use_container_width=True)
        _export_buttons(pd.DataFrame(grid_rows), f"{table['code'] or 'rate_table'}_page_{page}", f"table_page_{selected_id}")
        if st.button("Prepare full table CSV", key=f"csv_prepare_{selected_id}"):
            all_data = []
            for row in conn.execute("SELECT row_index,dimensions_json,factor_values_json FROM table_rows WHERE table_id=? ORDER BY row_index", (selected_id,)):
                all_data.append({"row": row[0], **(_json(row[1], {}) or {}), **(_json(row[2], {}) or {})})
            csv = pd.DataFrame(all_data).to_csv(index=False).encode("utf-8")
            st.download_button("Download CSV", csv, f"{table['code'] or 'rate_table'}.csv", "text/csv", key=f"csv_{selected_id}")
        used_by = [dict(row) for row in conn.execute("""SELECT DISTINCT r.id,r.code,r.name FROM routines r
            JOIN "references" x ON x.routine_id=r.id WHERE x.table_id=? ORDER BY r.name""", (selected_id,))]
        st.markdown("**Used by routines**")
        st.dataframe(pd.DataFrame(used_by), hide_index=True, use_container_width=True)
        _explain(conn, "table", str(selected_id), {k: table[k] for k in ["code","name","description","ratebook","state","line_of_business","dimensions","factors","row_count"]})


def render_routines():
    st.title("Rating Routines")
    with connect() as conn:
        _findings(conn)
        query = st.text_input("Search routine name, code, or description")
        sql = "SELECT r.id,r.code,r.name,r.description,b.name ratebook,b.state FROM routines r JOIN ratebooks b ON b.id=r.ratebook_id"
        params = []
        if query:
            sql += " WHERE r.name LIKE ? OR r.code LIKE ? OR r.description LIKE ?"; params = [f"%{query}%"]*3
        sql += " ORDER BY b.name,r.name LIMIT 5000"
        routines = [dict(row) for row in conn.execute(sql, params)]
        if not routines:
            st.info("No routines were parsed. Scan ratebook XML to populate routines.")
            return
        routine_id = st.selectbox("Select a routine", [row["id"] for row in routines],
                                  format_func=lambda value: next(f"{r['ratebook']} · {r['code'] or r['name']}" for r in routines if r["id"] == value))
        routine = dict(conn.execute("SELECT * FROM routines WHERE id=?", (routine_id,)).fetchone())
        steps = [dict(row) for row in conn.execute("SELECT * FROM routine_steps WHERE routine_id=? ORDER BY sort_order", (routine_id,))]
        st.subheader(routine["name"] or routine["code"])
        st.caption(f"{routine['ratebook_id']} · {routine['code']} · {routine['description'] or 'No description in XML'}")
        left, right = st.columns(2)
        with left:
            st.markdown("**Inputs**")
            st.dataframe(pd.DataFrame(_json(routine["inputs_json"], [])), hide_index=True, use_container_width=True)
        with right:
            st.markdown("**Outputs**")
            st.dataframe(pd.DataFrame(_json(routine["outputs_json"], []), columns=["output"]), hide_index=True, use_container_width=True)
        if steps:
            labels = [f"{step['sort_order']}. {step['name']}" for step in steps]
            fig = go.Figure()
            fig.add_trace(go.Scatter(x=list(range(len(steps))), y=[0]*len(steps), mode="lines",
                                     line={"color":"#89a99b","width":3}, hoverinfo="skip"))
            fig.add_trace(go.Scatter(x=list(range(len(steps))), y=[0]*len(steps), mode="markers+text",
                                     marker={"size":28,"color":"#2b8068"}, text=[str(step['sort_order']) for step in steps],
                                     textposition="middle center", textfont={"color":"white"},
                                     hovertext=[step['expression'] for step in steps], hovertemplate="%{hovertext}<extra></extra>"))
            fig.update_layout(title="Ordered routine steps", showlegend=False, xaxis={"visible":False}, yaxis={"visible":False}, height=190, margin={"l":10,"r":10,"t":40,"b":10})
            st.plotly_chart(fig, use_container_width=True)
            grid = []
            for step in steps:
                grid.append({"Order":step["sort_order"],"Step":step["name"],"Type":step["step_type"],
                             "Expression":step["expression"],"Tables":", ".join(_json(step["tables_json"], [])),
                             "Factors":", ".join(_json(step["factors_json"], [])),
                             "Conditions": " · ".join(_json(step["conditions_json"], []))})
            st.dataframe(pd.DataFrame(grid), hide_index=True, use_container_width=True)
            _export_buttons(pd.DataFrame(grid), "routine_steps", f"routine_steps_{routine_id}")
        _explain(conn, "routine", str(routine_id), {"code":routine["code"],"name":routine["name"],"description":routine["description"],
                "inputs":_json(routine["inputs_json"],[]),"outputs":_json(routine["outputs_json"],[]),
                "steps":[{"order":s["sort_order"],"name":s["name"],"expression":s["expression"],
                           "tables":_json(s["tables_json"],[]),"factors":_json(s["factors_json"],[]),
                           "conditions":_json(s["conditions_json"],[])} for s in steps[:100]]})


def render_factors():
    st.title("Factors & Parameters")
    with connect() as conn:
        _findings(conn)
        query = st.text_input("Search factors and parameters")
        role = st.selectbox("Kind", ["All", "factor", "parameter"])
        sql = """SELECT f.id,f.name,f.data_type,f.role,f.min_value,f.max_value,f.mean_value,f.stddev,f.value_count,
            b.name ratebook,t.code table_code,t.name table_name,r.code routine_code,r.name routine_name
            FROM factors f JOIN ratebooks b ON b.id=f.ratebook_id LEFT JOIN rate_tables t ON t.id=f.table_id
            LEFT JOIN routines r ON r.id=f.routine_id WHERE 1=1"""
        params=[]
        if query:
            sql += " AND f.name LIKE ?"; params.append(f"%{query}%")
        if role!="All":
            sql += " AND f.role=?"; params.append(role)
        sql += " ORDER BY b.name,f.name LIMIT 10000"
        factors=[dict(row) for row in conn.execute(sql,params)]
        if not factors:
            st.info("No factors or parameters match the selected filters.")
            return
        frame=pd.DataFrame(factors)
        st.caption(f"{len(frame):,} factors/parameters · numeric ranges are parsed directly from table rows")
        frame["outlier_range"] = frame.apply(lambda row: bool(row["stddev"] and row["min_value"] is not None and
            (row["min_value"] < row["mean_value"]-3*row["stddev"] or row["max_value"] > row["mean_value"]+3*row["stddev"])),axis=1)
        st.dataframe(frame,hide_index=True,use_container_width=True,height=500)
        _export_buttons(frame, "factors", "factors_list")
        chosen=st.selectbox("Explain one factor",[item["id"] for item in factors],
                            format_func=lambda value: next(f"{item['name']} · {item['role']} · {item['ratebook']}" for item in factors if item["id"]==value))
        factor=next(item for item in factors if item["id"]==chosen)
        uses=[dict(row) for row in conn.execute("""SELECT DISTINCT t.code table_code,t.name table_name,r.code routine_code,r.name routine_name
            FROM "references" x LEFT JOIN rate_tables t ON t.id=x.table_id LEFT JOIN routines r ON r.id=x.routine_id
            WHERE x.factor_id=?""",(chosen,))]
        st.markdown("**Where used**")
        st.dataframe(pd.DataFrame(uses),hide_index=True,use_container_width=True)
        _explain(conn,"factor",str(chosen),{k:factor[k] for k in ["name","data_type","role","min_value","max_value","mean_value","stddev","value_count","table_code","table_name","routine_code","routine_name"]})


def render_dependency_map():
    st.title("Dependency Map")
    with connect() as conn:
        _findings(conn)
        books=_book_options(conn)
        if not books:
            st.info("No ratebook dependency data is available yet.")
            return
        book_id=st.selectbox("Ratebook",[row["id"] for row in books],format_func=lambda value:next(row["name"] for row in books if row["id"]==value))
        node_filter=st.multiselect("Show node types",["routine","table","factor"],default=["routine","table","factor"])
        routines=[dict(row) for row in conn.execute("SELECT id,code,name FROM routines WHERE ratebook_id=? ORDER BY name LIMIT 500",(book_id,))] if "routine" in node_filter else []
        tables=[dict(row) for row in conn.execute("SELECT id,code,name FROM rate_tables WHERE ratebook_id=? ORDER BY name LIMIT 700",(book_id,))] if "table" in node_filter else []
        factors=[dict(row) for row in conn.execute("SELECT id,name,table_id,routine_id FROM factors WHERE ratebook_id=? ORDER BY name LIMIT 1000",(book_id,))] if "factor" in node_filter else []
        nodes={};edges=[]
        for row in routines:nodes[f"r{row['id']}"]={"label":row["code"] or row["name"],"kind":"routine"}
        for row in tables:nodes[f"t{row['id']}"]={"label":row["code"] or row["name"],"kind":"table"}
        for row in factors:nodes[f"f{row['id']}"]={"label":row["name"],"kind":"factor"}
        for ref in conn.execute('SELECT routine_id,table_id,factor_id,reference_type FROM "references" WHERE ratebook_id=?', (book_id,)):
            source=f"r{ref[0]}" if ref[0] is not None else None
            table=f"t{ref[1]}" if ref[1] is not None else None
            factor=f"f{ref[2]}" if ref[2] is not None else None
            if source and table and source in nodes and table in nodes:edges.append((source,table))
            if source and factor and source in nodes and factor in nodes:edges.append((source,factor))
            if table and factor and table in nodes and factor in nodes:edges.append((table,factor))
        choices=list(nodes)
        chosen=st.selectbox("Highlight a node",["None",*choices],format_func=lambda value:"None" if value=="None" else f"{nodes[value]['kind']}: {nodes[value]['label']}") if nodes else "None"
        adjacent_keys={item[1] if item[0]==chosen else item[0] for item in edges if chosen in item} if chosen!="None" else set()
        try:
            import networkx as nx
            graph=nx.Graph();graph.add_nodes_from(nodes);graph.add_edges_from(edges)
            positions=nx.spring_layout(graph,seed=12,k=0.6,iterations=35) if nodes else {}
            edge_x=[];edge_y=[]
            for a,b in graph.edges:
                edge_x += [positions[a][0],positions[b][0],None];edge_y += [positions[a][1],positions[b][1],None]
            fig=go.Figure()
            fig.add_trace(go.Scatter(x=edge_x,y=edge_y,mode="lines",line={"width":1,"color":"#9aada3"},hoverinfo="skip"))
            colors={"routine":"#4f73a5","table":"#26866c","factor":"#cc9752"}
            for kind,color in colors.items():
                selected=[node for node,value in nodes.items() if value["kind"]==kind]
                if not selected:continue
                fig.add_trace(go.Scatter(x=[positions[node][0] for node in selected],y=[positions[node][1] for node in selected],
                    mode="markers+text",name=kind.title(),text=[nodes[node]["label"] for node in selected],textposition="top center",
                    marker={"size":[17 if node==chosen else 14 if node in adjacent_keys else 9 for node in selected],
                            "color":[color if chosen=="None" or node==chosen or node in adjacent_keys else "#cbd3ce" for node in selected]},
                    hovertext=[nodes[node]["label"] for node in selected],hovertemplate="%{hovertext}<extra></extra>"))
            fig.update_layout(height=650,showlegend=True,xaxis={"visible":False},yaxis={"visible":False},margin={"l":10,"r":10,"t":20,"b":10})
            st.plotly_chart(fig,use_container_width=True)
            st.caption(f"Graph capped at 500 routines, 700 tables and 1,000 factors to keep the local CPU workload responsive.")
        except ImportError:
            st.error("Install networkx to render the dependency graph.")
        if chosen!="None":
            st.write("Connected items:",", ".join(nodes[item]["label"] for item in sorted(adjacent_keys)) or "None recorded")


def render_compare():
    st.title("Compare Ratebooks")
    with connect() as conn:
        _findings(conn)
        books=_book_options(conn)
        if len(books)<2:
            st.info("At least two parsed ratebooks are needed for a comparison.")
            return
        labels={row["id"]:f"{row['name']} · {row['file_name']} · {row['version']}" for row in books}
        left,right=st.columns(2)
        old_id=left.selectbox("Previous version",list(labels),format_func=lambda value:labels[value],key="compare_old")
        new_id=right.selectbox("New version",list(labels),index=min(1,len(labels)-1),format_func=lambda value:labels[value],key="compare_new")
        if old_id==new_id:
            st.warning("Choose two different ratebooks.")
            return
        result=compare_books(conn,old_id,new_id)
        tabs=st.tabs(["Rate tables","Routines","Factors","Numeric row changes"])
        for tab,key in zip(tabs,["tables","routines","factors"]):
            with tab:
                diff=result[key]
                c1,c2,c3=st.columns(3);c1.metric("Added",len(diff["added"]));c2.metric("Removed",len(diff["removed"]));c3.metric("Changed",len(diff["changed"]))
                for label in ("added","removed","changed"):
                    with st.expander(f"{label.title()} · {len(diff[label])}"):
                        st.dataframe(pd.DataFrame(diff[label]),hide_index=True,use_container_width=True)
        with tabs[3]:
            changes=result["value_changes"]
            if changes:
                st.caption("Matched rows by exact dimension values; percent change is omitted when the prior value is zero.")
                st.dataframe(pd.DataFrame(changes),hide_index=True,use_container_width=True)
                _export_buttons(pd.DataFrame(changes), "rate_changes", "rate_changes")
            else:
                st.info("No numeric factor changes were found for rows whose dimensions match exactly.")


def render_data_quality():
    st.title("Data Quality")
    with connect() as conn:
        _findings(conn)
        warnings=[dict(row) for row in conn.execute("SELECT file_path,tag,message,context_json FROM parse_warnings ORDER BY file_path,tag LIMIT 2000")]
        if warnings:
            st.subheader("Parser warnings")
            st.caption(f"{len(warnings):,} warnings shown · unknown tags are logged rather than stopping the scan")
            st.dataframe(pd.DataFrame([{**row,"context":_json(row.pop("context_json"),{})} for row in warnings]),hide_index=True,use_container_width=True,height=300)
        quality=data_quality(conn)
        cards=[("Duplicate / overlapping rows",quality["duplicates"]),("Missing dimension values",quality["missing_dimensions"]),
               ("Effective-date gaps",quality["date_gaps"]),("Tables never used by a routine",quality["orphan_tables"]),
               ("Routine references to missing tables",quality["unresolved_tables"]),("Extreme numeric ranges",quality["outliers"])]
        for title,rows in cards:
            with st.expander(f"{title} · {len(rows):,}",expanded=title=="Routine references to missing tables" and bool(rows)):
                if rows:
                    frame = pd.DataFrame(rows)
                    st.dataframe(frame,hide_index=True,use_container_width=True)
                    _export_buttons(frame, f"data_quality_{title.lower().replace(' ', '_')}", f"quality_{title}")
                else:
                    st.success("No findings in parsed data.")
