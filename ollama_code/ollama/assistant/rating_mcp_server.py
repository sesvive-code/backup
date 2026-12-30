"""Rating-only MCP server, independent of the school database and email tools."""
import argparse
from mcp.server.fastmcp import FastMCP
from core.ask_ratebook import register_ratebook_tools
from core.rating_knowledge import register_rating_knowledge_tools
from rag.service import register_rag_tools

mcp=FastMCP('rating-knowledge',host='127.0.0.1',port=8771,stateless_http=True,json_response=True)
register_ratebook_tools(mcp)
register_rating_knowledge_tools(mcp)
register_rag_tools(mcp)

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--http',action='store_true',help='Serve shared MCP endpoint at http://127.0.0.1:8771/mcp')
    args=parser.parse_args()
    mcp.run(transport='streamable-http' if args.http else 'stdio')
