"""Read-only, assumption-based migration planning; never executes a migration."""
import math

SCENARIOS = {'platform': 'New rating platform', 'upgrade': 'PolicyCenter upgrade', 'rollout': 'Ratebook edition rollout'}
DEFAULTS = {'table_days': .5, 'routine_days': 1.0, 'test_days': .5, 'discovery_days': 3.0, 'cutover_days': 3.0}
CHECKS = {'target', 'mapping', 'baseline', 'environments', 'rollback'}


def assess(store, payload):
    if not isinstance(payload, dict):
        raise ValueError('Assessment inputs must be a JSON object.')
    allowed = {'edition', 'scenario', 'source', 'target', 'team', 'days_per_week', 'contingency', 'assumptions', 'confirmed'}
    if set(payload) - allowed:
        raise ValueError('Unknown assessment input.')
    edition = payload.get('edition', store.default_book().edition)
    if isinstance(edition, bool) or not isinstance(edition, int) or edition not in store.editions():
        raise ValueError('Choose an available edition.')
    scenario = payload.get('scenario', 'platform')
    if not isinstance(scenario, str) or scenario not in SCENARIOS:
        raise ValueError('Choose a supported migration scenario.')
    def number(value, label, low, high):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not low <= value <= high:
            raise ValueError(f'{label} must be between {low} and {high}.')
        return float(value)
    team = number(payload.get('team', 2), 'Team size', 1, 100)
    if not team.is_integer():
        raise ValueError('Team size must be a whole number.')
    days = number(payload.get('days_per_week', 4), 'Productive days per person per week', .5, 5)
    contingency = number(payload.get('contingency', 25), 'Contingency percentage', 0, 100)
    assumptions = payload.get('assumptions', {})
    if not isinstance(assumptions, dict) or set(assumptions) - set(DEFAULTS):
        raise ValueError('Invalid effort assumptions.')
    units = {key: number(assumptions.get(key, default), key, .01, 1000) for key, default in DEFAULTS.items()}
    labels = {}
    for key in ('source', 'target'):
        value = payload.get(key, '')
        if not isinstance(value, str) or len(value) > 200:
            raise ValueError(f'{key} must be text under 200 characters.')
        labels[key] = value.strip()
    confirmed = payload.get('confirmed', [])
    if not isinstance(confirmed, list) or any(not isinstance(v, str) or v not in CHECKS for v in confirmed):
        raise ValueError('Invalid discovery checklist.')
    book = store.get_book(edition)
    resolved = [store.resolve_table(code, edition) for code in book.tables]
    missing = sorted({code for r in book.routines.values() for code in r.tables if code not in book.tables})
    scope = {'edition': edition, 'source_file': book.source_file, 'tables': len(book.tables),
             'resolved_rows': sum(len(t.rows) for t, _, _ in resolved), 'inherited_tables': sum(bool(i) for _, _, i in resolved),
             'routines': len(book.routines), 'routine_steps': sum(len(r.lines) for r in book.routines.values()),
             'unresolved_references': missing}
    table = scope['tables'] * units['table_days']
    routine = scope['routines'] * units['routine_days']
    testing = (scope['tables'] + scope['routines']) * units['test_days']
    phase_data = [
        ('Discover and baseline', units['discovery_days'], 'Confirm source/target versions, scope, integrations and representative rating cases.', 'Approved scope and saved baseline premiums.'),
        ('Map data and dependencies', table * .3 + routine * .2, 'Map schemas, match operators, defaults, effective dates, rounding and routine dependencies.', 'Reviewed mappings; every dependency has an owner.'),
        ('Convert and configure', table * .7 + routine * .8, 'Transform tables and routines in a sandbox; resolve inherited rows and references absent from the XML export.', 'Target loads successfully and configuration review passes.'),
        ('Parity and regression', testing, 'Compare source and target results for boundaries, defaults, renewals and representative risks; resolve differences.', 'Agreed tolerances met and regression evidence signed off.'),
        ('UAT and controlled cutover', units['cutover_days'], 'Run business UAT, rehearse deployment and rollback, then monitor a controlled release.', 'Business approval, rollback rehearsal and production monitoring complete.')]
    factor = 1 + contingency / 100
    phases = [{'name': name, 'low_days': round(base * factor, 2), 'high_days': round(base * 1.75 * factor, 2), 'steps': step, 'exit_criteria': exit_} for name, base, step, exit_ in phase_data]
    low = round(sum(p['low_days'] for p in phases), 2)
    high = round(sum(p['high_days'] for p in phases), 2)
    questions = ['Confirm target platform/version and supported import interfaces.', 'Assess Gosu customizations, external integrations, data volumes and environments outside the XML.', 'Agree premium parity tolerance, test-case coverage, approval owners and release windows.']
    if missing:
        questions.append('Investigate references absent from this edition (the XML may be partial): ' + ', '.join(missing))
    return {'scope': scope, 'inputs': {'edition': edition, 'scenario': scenario, **labels, 'team': int(team), 'days_per_week': days, 'contingency': contingency, 'assumptions': units, 'confirmed': sorted(set(confirmed))},
            'scenario_label': SCENARIOS[scenario], 'status': 'Discovery checklist confirmed' if CHECKS <= set(confirmed) and all(labels.values()) and not missing else 'Needs discovery',
            'phases': phases, 'estimate': {'low_days': low, 'high_days': high, 'low_weeks': round(low / (team * days), 1), 'high_weeks': round(high / (team * days), 1)},
            'open_questions': questions, 'limitations': 'Illustrative planning assumptions, not a vendor quote or compatibility assessment. XML scope only; integrations, policy data migration, licensing and infrastructure are excluded. Calendar weeks assume fully divisible work; sequential phases, specialist availability and approvals can extend elapsed time.',
            'formula': 'Mapping + conversion = tables × table days + routines × routine days. Testing = (tables + routines) × test days. Add fixed discovery and cutover days. Low = total × (1 + contingency/100); high = low × 1.75. Weeks = person-days / (team × productive days/week). Scenario labels guide discovery and do not automatically change unit effort.'}
