"""User-facing categories that collect physical knowledge roots by purpose."""

SOURCE_GROUPS = {
    'RateBooks': {'ratebooks'},
    'Documents': {'rating_docs', 'muni_pc_docs', 'muni_pc_java_docs', 'muni_documents', 'general'},
    'Code': {'rating_code', 'muni_pc_code'},
}


def group_projects(group, configured):
    return SOURCE_GROUPS.get(group, set()) & set(configured)


def group_for_project(project):
    return next((group for group, projects in SOURCE_GROUPS.items() if project in projects), project)
