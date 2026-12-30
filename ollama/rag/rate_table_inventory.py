"""Deterministic inventory of RateTable definitions in Guidewire ratebook XML."""
from collections import defaultdict
import os
from pathlib import Path
import xml.etree.ElementTree as ET

from .access import permitted


def _local_name(tag):
    return tag.rsplit('}', 1)[-1].split(':')[-1]


def inventory_rate_tables(root, max_file_bytes=20_000_000):
    """Count unique Definition public-ids, not ratebook references or versions.

    Guidewire ratebook exports contain definitions as non-empty RateTable
    elements directly under RateTables. Each points to its table definition via
    Definition/@public-id. Table records in other sections (and self-closing
    references) are intentionally excluded. Repeated definition IDs across
    books/editions count once; this is an inventory of distinct definitions.
    """
    root = Path(root).resolve()
    definitions = defaultdict(set)
    warnings = []
    xml_files = 0
    for folder, dirs, names in os.walk(root, followlinks=False):
        dirs[:] = sorted(name for name in dirs if (Path(folder, name).is_dir()
                        and not Path(folder, name).is_symlink()
                        and name not in {'demo', 'ratebooks-backup', '.git', 'indexes', 'hybrid_index'}))
        for name in sorted(names):
            path = Path(folder, name)
            if path.suffix.lower() != '.xml' or not permitted(path, root, {'.xml'}):
                continue
            xml_files += 1
            try:
                if path.stat().st_size > max_file_bytes:
                    warnings.append(f'{path.relative_to(root).as_posix()}: exceeds configured XML scan size limit')
                    continue
                tree = ET.parse(path)
            except ET.ParseError:
                warnings.append(f'{path.relative_to(root).as_posix()}: XML could not be parsed')
                continue
            except OSError:
                warnings.append(f'{path.relative_to(root).as_posix()}: file could not be read')
                continue
            relative = path.relative_to(root).as_posix()
            found_section = False
            for parent in tree.iter():
                if _local_name(parent.tag) != 'RateTables':
                    continue
                found_section = True
                for table in parent:
                    if _local_name(table.tag) != 'RateTable' or not list(table):
                        continue
                    table_id = table.attrib.get('public-id')
                    definition_id = next((element.attrib.get('public-id') for element in table
                                          if _local_name(element.tag) == 'Definition'), None)
                    if not table_id or not definition_id:
                        warnings.append(f'{relative}: RateTable definition identity is missing')
                        continue
                    definitions[definition_id].add((relative, table_id))
            if not found_section:
                warnings.append(f'{relative}: no RateTables section found')
    if not xml_files:
        warnings.append('No XML ratebook exports found in the configured root')
    return definitions, warnings


def inventory_citations(definitions, project='ratebooks'):
    """Build source citations listing definition IDs actually parsed per file."""
    by_path = defaultdict(set)
    for definition_id, instances in definitions.items():
        for path, table_id in instances:
            by_path[path].add((definition_id, table_id))
    return [{'project': project, 'path': path,
             'location': f'RateTables definitions ({len(entries)} distinct definition IDs in this file)',
             'line_start': 0, 'kind': 'rate_table_inventory',
             'text': '\n'.join(f'Definition public-id="{definition_id}" (RateTable public-id="{table_id}")'
                               for definition_id, table_id in sorted(entries))}
            for path, entries in sorted(by_path.items())]
