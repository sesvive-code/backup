"""Generate deterministic synthetic XML ratebooks for UI/scale testing, never live rates."""
import argparse
from datetime import date
from decimal import Decimal
import json
from pathlib import Path
import xml.etree.ElementTree as ET

from project_paths import DATA_DIR

REGIONS = ['California', 'Texas', 'New York', 'Florida', 'Illinois', 'Pennsylvania', 'Ohio', 'Georgia',
           'North Carolina', 'Michigan', 'New Jersey', 'Virginia', 'Washington', 'Arizona',
           'Massachusetts', 'Tennessee', 'Indiana', 'Missouri', 'Maryland', 'Colorado']
STATUSES = ['Active', 'Stage', 'Retired', 'Active', 'Draft']


def element(parent, tag, text=None, **attrs):
    child = ET.SubElement(parent, tag, attrs)
    if text is not None:
        child.text = str(text)
    return child


def column(parent, name, kind, physical, order):
    item = element(parent, 'RateTableColumn')
    for key, value in [('ColumnName', name), ('ColumnType', kind), ('PhysicalColumnName', physical), ('SortOrder', order)]:
        element(item, key, value)


def synthetic_xml(index):
    region = REGIONS[(index - 1) % len(REGIONS)]
    code = f'demo_pa_{index:04d}'
    edition = 1 + (index - 1) % 4
    root = ET.Element('import', {'xmlns': 'http://guidewire.com/pc/exim/import', 'version': 'synthetic-demo-v1'})
    root.append(ET.Comment('SYNTHETIC TEST DATA. Not a filed ratebook or a vendor-certified import.'))
    book = element(root, 'RateBook', **{'public-id': code})
    for key, value in [('BookCode', code), ('BookName', f'DEMO · {region} Personal Auto {index:02d}'),
                       ('BookDesc', 'Synthetic dashboard sample; do not use for insurance decisions.'),
                       ('BookEdition', edition), ('Status', STATUSES[(index - 1) % 5]),
                       ('EffectiveDate', date(2025 + index % 3, 1 + index % 12, 1).isoformat()),
                       ('BookJurisdiction', region), ('PolicyLine', 'PersonalAutoLine'), ('DemoData', 'true')]:
        element(book, key, value)
    tables_node = element(book, 'RateTables')
    element(book, 'RateBookCalcRoutines')
    multiplier = Decimal('0.70') + Decimal(index) / 25
    specs = [
        ('BaseRate', 'Base rate', 'CoverageName', 'String', 'str1',
         [('Collision', 230 + index * 11), ('Comprehensive', 125 + index * 7), ('Liability', 320 + index * 13), ('MedicalPayments', 65 + index * 3)]),
        ('DriverAgeFactor', 'Driver age factor', 'DriverAge', 'range', 'int1',
         [(18 + i * 5, 22 + i * 5, Decimal('1.80') - Decimal(i) / 12 + Decimal(index) / 100) for i in range(5 + index % 5)]),
        ('VehicleAgeFactor', 'Vehicle age factor', 'VehicleAge', 'range', 'int1',
         [(i * 3, i * 3 + 2, Decimal('1.15') - Decimal(i) / 20 + Decimal(index) / 200) for i in range(4 + index % 4)]),
        ('DeductibleFactor', 'Deductible factor', 'Deductible', 'Integer', 'int1',
         [(v, Decimal('1.20') - Decimal(i) / 8 + Decimal(index) / 250) for i, v in enumerate([100, 250, 500, 1000, 2000])]),
        ('TerritoryFactor', 'Territory factor', 'Territory', 'String', 'str1',
         [(f'T{i+1:02d}', Decimal('0.85') + Decimal(i) / 15 + Decimal(index) / 150) for i in range(3 + index % 9)]),
        ('SafeDriverDiscount', 'Safe driver discount', 'Eligible', 'Boolean', 'bit1',
         [('true', Decimal('0.90') - Decimal(index % 8) / 100), ('false', 1)]),
    ]
    if index % 2:
        specs.append(('MileageFactor', 'Annual mileage factor', 'AnnualMileage', 'range', 'int1',
                      [(i * 5000, i * 5000 + 4999, Decimal('0.80') + Decimal(i) / 8) for i in range(3 + index % 4)]))
    if index % 3:
        specs.append(('PaymentPlanFactor', 'Payment plan factor', 'PaymentPlan', 'String', 'str1',
                      [('Annual', Decimal('0.95')), ('Monthly', Decimal('1.03') + Decimal(index) / 1000)]))
    for number, (table_code, name, parameter, kind, physical, rows) in enumerate(specs, 1):
        pid, did = f'{code}:table:{number}', f'{code}:definition:{number}'
        table = element(tables_node, 'RateTable', **{'public-id': pid})
        element(table, 'Definition', **{'public-id': did})
        definition = element(root, 'RateTableDefinition', **{'public-id': did})
        element(definition, 'TableCode', table_code)
        element(definition, 'TableName', name)
        column(element(definition, 'Factors'), 'BaseRate' if table_code == 'BaseRate' else 'Factor', 'Decimal', 'dec1', 1)
        match = element(element(definition, 'MatchOps'), 'RateTableMatchOp')
        element(match, 'Name', parameter)
        element(match, 'MatchOpDefinition', **{'public-id': 'RangeMatchOp' if kind == 'range' else 'ExactMatchOp'})
        params = element(match, 'Params')
        if kind == 'range':
            column(params, parameter + 'Min', 'Integer', 'int1', 1)
            column(params, parameter + 'Max', 'Integer', 'int2', 2)
        else:
            column(params, parameter, kind, physical, 1)
        for row_number, values in enumerate(rows, 1):
            row = element(root, 'GenericRateFactorRow', **{'public-id': f'{pid}:row:{row_number}'})
            element(row, 'RateTable', **{'public-id': pid})
            if kind == 'range':
                low, high, factor = values
                element(row, 'int1', low)
                element(row, 'int2', high)
            else:
                value, factor = values
                element(row, physical, value)
            amount = Decimal(str(factor)) * multiplier if table_code == 'BaseRate' else Decimal(str(factor))
            element(row, 'dec1', format(amount.quantize(Decimal('0.0001')), 'f'))
    coverages = ['Collision', 'Comprehensive', 'Liability', 'MedicalPayments'][:2 + index % 3]
    for number, coverage in enumerate(coverages, 1):
        routine = element(root, 'CalcRoutineDefinition', **{'public-id': f'{code}:routine:{number}'})
        element(routine, 'Code', coverage + '_DEMO_RR')
        element(routine, 'Name', coverage + ' synthetic rating routine')
        steps = element(routine, 'Steps')
        for order, (variable, table_code, parameter) in enumerate([
                ('Base', 'BaseRate', 'CoverageName'), ('Driver', 'DriverAgeFactor', 'DriverAge'),
                ('Vehicle', 'VehicleAgeFactor', 'VehicleAge'), ('Territory', 'TerritoryFactor', 'Territory')], 1):
            step = element(steps, 'CalcStepDefinition')
            element(step, 'SortOrder', order)
            element(step, 'StepType', 'assignment')
            element(step, 'StoreLocation', variable)
            operand = element(element(step, 'Operands'), 'CalcStepDefinitionOperand')
            for key, value in [('OperandOrder', 1), ('OperatorType', 'store'), ('OperandType', 'ratetable'), ('TableCode', table_code)]:
                element(operand, key, value)
            arg = element(element(operand, 'ArgumentSources'), 'CalcStepDefinitionArgument')
            element(arg, 'Parameter', parameter)
            element(arg, 'OperandType', 'constant' if parameter == 'CoverageName' else 'inscope')
            if parameter == 'CoverageName':
                element(arg, 'ConstantValue', coverage)
            else:
                element(arg, 'InScopeParam', 'risk')
                element(arg, 'InScopeValue', parameter)
        step = element(steps, 'CalcStepDefinition')
        for key, value in [('SortOrder', 5), ('StepType', 'assignment'), ('InScopeParam', 'costdata'), ('InScopeValue', 'AdjustedRate')]:
            element(step, key, value)
        operands = element(step, 'Operands')
        for order, variable in enumerate(['Base', 'Driver', 'Vehicle', 'Territory'], 1):
            operand = element(operands, 'CalcStepDefinitionOperand')
            for key, value in [('OperandOrder', order), ('OperatorType', 'store' if order == 1 else 'multiplication'),
                               ('OperandType', 'localvar'), ('VariableName', variable), ('VariableFieldName', 'BaseRate' if variable == 'Base' else 'Factor')]:
                element(operand, key, value)
    ET.indent(root)
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def generate(directory, count=20):
    if not 1 <= count <= 1000:
        raise ValueError('count must be between 1 and 1000')
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    names = []
    for index in range(1, count + 1):
        path = directory / f'DEMO_PA_{index:04d}.xml'
        data = synthetic_xml(index)
        if path.exists() and path.read_bytes() != data:
            raise ValueError(f'Refusing to overwrite modified file: {path.name}')
        if not path.exists():
            path.write_bytes(data)
        names.append(path.name)
    return names


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--count', type=int, default=20)
    parser.add_argument('--output', type=Path, default=DATA_DIR / 'demo' / 'ratebooks')
    args = parser.parse_args()
    names = generate(args.output, args.count)
    print(json.dumps({'synthetic': True, 'generated': len(names), 'directory': str(args.output)}, indent=2))


if __name__ == '__main__':
    main()
