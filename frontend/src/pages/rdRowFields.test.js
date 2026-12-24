import test from 'node:test';
import assert from 'node:assert/strict';
import { concreteVolumeProduct, rowFields } from './rdRowFields.js';

const keys = (fields) => fields.map(([key]) => key);

test('concrete formula shows exact decimal values', () => {
  assert.equal(concreteVolumeProduct('5', '5,81'), '29.05');
  assert.equal(concreteVolumeProduct('10', '0.0000001'), '0.000001');
  assert.equal(concreteVolumeProduct('', '5.81'), null);
});

test('concrete and rebar editors expose their own fields for new and existing rows', () => {
  for (const row of [null, { pos: '1', name: 'Плита' }]) {
    const concrete = keys(rowFields('spec_concrete', row).primary);
    assert.ok(concrete.includes('concrete_class') && concrete.includes('volume_m3'));
    assert.ok(!concrete.includes('steel_class') && !concrete.includes('diameter_mm'));
    const rebar = keys(rowFields('spec_rebar', row).primary);
    assert.ok(rebar.includes('steel_class') && rebar.includes('diameter_mm') && rebar.includes('mass_total_kg'));
    assert.ok(!rebar.includes('concrete_class') && !rebar.includes('volume_m3'));
  }
});

test('mixed material summaries and saved unusual fields remain reviewable', () => {
  const summary = rowFields('spec_coupler', { group: 'Материалы', name: 'Бетон В25', volume_m3: '12.5', diameter_mm: 16 });
  assert.equal(summary.concreteSummary, true);
  assert.ok(keys(summary.primary).includes('volume_m3'));
  assert.ok(!keys(summary.primary).includes('diameter_mm'));
  assert.deepEqual(keys(summary.additional), ['diameter_mm']);
  const rebar = rowFields('spec_rebar', { steel_class: 'А500С', concrete_class: 'В25', length_variable: false });
  assert.deepEqual(keys(rebar.additional), ['concrete_class']);
});

test('other specification types expose fields used by their sources', () => {
  const expected = {
    spec_coupler: ['diameter_mm', 'qty'], spec_assembly: ['parent_pos', 'steel_class', 'mass_unit_kg'],
    spec_embedded: ['parent_pos', 'qty'], spec_anchor: ['parent_pos', 'qty'], spec_aux: ['concrete_class', 'qty', 'unit'],
    spec_metal: ['designation', 'note'], spec_network: ['element_mark', 'designation', 'unit'],
    work_quantities: ['element_mark', 'qty', 'unit'],
  };
  for (const [kind, required] of Object.entries(expected)) {
    const fields = keys(rowFields(kind, null).primary);
    for (const key of required) assert.ok(fields.includes(key), `${kind}: ${key}`);
    assert.ok(!fields.includes('volume_m3'), kind);
  }
  assert.ok(keys(rowFields('unknown', null).primary).includes('steel_class'));
  assert.ok(keys(rowFields('unknown', null).primary).includes('concrete_class'));
});
