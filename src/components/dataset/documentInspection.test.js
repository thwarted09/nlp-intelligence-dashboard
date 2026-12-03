import assert from 'node:assert/strict';
import { describe, it } from 'node:test';
import {
  formatDocumentFieldValue,
  formatRawMongoDocument,
  getDocumentFieldValue,
  getVisibleDocumentFields,
  MAX_CELL_PREVIEW_LENGTH,
  MAX_VISIBLE_DOCUMENT_FIELDS,
} from './documentInspection.js';

describe('generic MongoDB document inspection', () => {
  it('discovers fields across different document shapes without fixed schema assumptions', () => {
    const documents = [
      { _id: 'one', text: 'extracted', rawMongo: { account: { name: 'Ada' }, enabled: true } },
      { _id: 'two', text: 'extracted', rawMongo: { readings: [1, null], label: 'sensor' } },
    ];

    assert.deepEqual(getVisibleDocumentFields(documents), {
      fields: ['account', 'enabled', 'readings', 'label'],
      totalFields: 4,
    });
  });

  it('uses only fields present on a rawMongo-less record and does not invent fields', () => {
    const document = { _id: 'one', text: 'selected text', source: 'archive', rawMongo: undefined };

    assert.deepEqual(getVisibleDocumentFields([document]), {
      fields: ['source'],
      totalFields: 1,
    });
    assert.equal(formatRawMongoDocument(document.rawMongo), null);
  });

  it('returns missing values distinctly and formats nulls, primitives, objects, and arrays', () => {
    const document = {
      _id: 'one',
      text: '',
      rawMongo: { nullable: null, active: false, count: 0, nested: { path: ['a', 'b'] } },
    };

    assert.equal(getDocumentFieldValue(document, 'missing'), undefined);
    assert.equal(formatDocumentFieldValue(getDocumentFieldValue(document, 'nullable')), 'null');
    assert.equal(formatDocumentFieldValue(false), 'false');
    assert.equal(formatDocumentFieldValue(0), '0');
    assert.equal(formatDocumentFieldValue(getDocumentFieldValue(document, 'nested')), '{"path": ["a", "b"]}');
  });

  it('caps the number of table fields for very wide documents', () => {
    const rawMongo = Object.fromEntries(
      Array.from({ length: 300 }, (_, index) => [`field_${index}`, index])
    );

    const fields = getVisibleDocumentFields([{ _id: 'wide', text: '', rawMongo }]);

    assert.equal(fields.fields.length, MAX_VISIBLE_DOCUMENT_FIELDS);
    assert.equal(fields.totalFields, 300);
  });

  it('limits cell previews for large values', () => {
    const preview = formatDocumentFieldValue('x'.repeat(500));

    assert.equal(preview.length, MAX_CELL_PREVIEW_LENGTH);
    assert.ok(preview.endsWith('...'));
  });

  it('previews large arrays without serializing every element into a table cell', () => {
    const preview = formatDocumentFieldValue(Array.from({ length: 10000 }, (_, index) => index));

    assert.match(preview, /^\[0, 1, 2,/);
    assert.match(preview, /9992 more/);
    assert.ok(preview.length <= MAX_CELL_PREVIEW_LENGTH);
  });

  it('preserves nested arrays and serialized MongoDB values in the original JSON view', () => {
    const rawMongo = {
      events: [{ value: null }, { value: ['first', 'second'] }],
      created: { $date: '2025-01-02T03:04:05.000Z' },
      amount: { $numberDecimal: '12.30' },
    };

    assert.deepEqual(JSON.parse(formatRawMongoDocument(rawMongo)), rawMongo);
  });

  it('formats deeply nested documents and safely handles unstringifiable values', () => {
    let nested = { value: 'leaf' };
    for (let depth = 0; depth < 100; depth += 1) nested = { child: nested };
    assert.ok(formatRawMongoDocument({ nested }));

    const cyclic = {};
    cyclic.self = cyclic;
    assert.equal(formatRawMongoDocument(cyclic), null);
    assert.match(formatDocumentFieldValue(cyclic), /Circular/);
  });
});
