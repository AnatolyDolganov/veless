export const FIELDS = [
  ['pos', 'Марка'], ['name', 'Наименование'], ['group', 'Группа'],
  ['designation', 'Обозначение'], ['element_mark', 'Марка элемента'], ['parent_pos', 'Родительская позиция'],
  ['steel_class', 'Класс стали'], ['concrete_class', 'Класс бетона'], ['concrete_grade', 'Марка бетона'],
  ['assembly_count', 'Количество изделий по ВРС'], ['diameter_mm', 'Диаметр, мм'], ['length_mm', 'Длина, мм'], ['qty', 'Количество'], ['unit', 'Ед.'],
  ['mass_unit_kg', 'Масса ед., кг'], ['mass_total_kg', 'Масса всего, кг'],
  ['volume_m3', 'Объём работ по РД (м³)'], ['plate_thickness_mm', 'Толщина плиты, мм'], ['note', 'Примечание'],
  ['volume_basis', 'Основание объёма'], ['volume_basis_reason', 'Источник подтверждения'],
  ['uncertain', 'Неопределённо'], ['length_variable', 'Переменная длина'], ['length_is_total', 'Погонная длина'],
];

export function concreteVolumeProduct(qty, volume) {
  const parse = (value) => {
    const raw = String(value ?? '').replace(',', '.');
    if (!/^\d+(?:\.\d+)?$/.test(raw) || raw.length > 100) return null;
    const [integer, fraction = ''] = raw.split('.');
    return { digits: BigInt(integer + fraction), scale: fraction.length };
  };
  const left = parse(qty), right = parse(volume);
  if (!left || !right) return null;
  const scale = left.scale + right.scale;
  const value = String(left.digits * right.digits).padStart(scale + 1, '0');
  if (!scale) return value;
  return `${value.slice(0, -scale)}.${value.slice(-scale)}`.replace(/\.?0+$/, '');
}

const COMMON = ['pos', 'name', 'designation', 'qty', 'unit', 'note', 'uncertain'];
const REBAR = ['group', 'element_mark', 'parent_pos', 'steel_class', 'assembly_count', 'diameter_mm', 'length_mm',
  'mass_unit_kg', 'mass_total_kg', 'length_variable', 'length_is_total'];
const CONCRETE = ['group', 'element_mark', 'concrete_class', 'concrete_grade', 'volume_m3', 'plate_thickness_mm'];
const BY_KIND = {
  spec_concrete: CONCRETE,
  spec_rebar: REBAR,
  spec_assembly: REBAR,
  spec_embedded: REBAR,
  spec_anchor: REBAR,
  spec_coupler: ['group', 'element_mark', 'diameter_mm', 'mass_unit_kg', 'mass_total_kg'],
  spec_aux: ['concrete_class'],
  spec_metal: ['element_mark', 'mass_unit_kg', 'mass_total_kg'],
  spec_network: ['element_mark'],
  work_quantities: ['element_mark'],
};

export function rowFields(kind, row) {
  // Some material summary tables contain reference concrete alongside other items.
  const concreteSummary = row?.group === 'Материалы' &&
    (row.concrete_class || row.concrete_grade || row.volume_m3 != null || /бетон/i.test(row.name || ''));
  const specific = concreteSummary ? CONCRETE : BY_KIND[kind];
  if (!specific) return { primary: FIELDS, additional: [] };
  const keys = new Set([...COMMON, ...specific]);
  return {
    concreteSummary: !!concreteSummary,
    primary: FIELDS.filter(([key]) => keys.has(key)),
    // Keep unusual values from existing or mixed tables visible and editable without crowding the main form.
    additional: FIELDS.filter(([key]) => !['volume_basis', 'volume_basis_reason'].includes(key)
      && !keys.has(key) && row?.[key] != null && row[key] !== '' && row[key] !== false),
  };
}
