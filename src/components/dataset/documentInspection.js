export const MAX_VISIBLE_DOCUMENT_FIELDS = 8;
export const MAX_CELL_PREVIEW_LENGTH = 160;
const MAX_PREVIEW_ITEMS = 8;
const MAX_PREVIEW_DEPTH = 3;

const isRecord = value => value !== null && typeof value === 'object' && !Array.isArray(value);

function stringifyPreview(value, depth = 0, visited = new WeakSet()) {
  if (value === null) return 'null';
  if (typeof value === 'string') return JSON.stringify(value);
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  if (typeof value === 'bigint') return JSON.stringify(value.toString());
  if (typeof value !== 'object') return JSON.stringify(String(value));
  if (depth >= MAX_PREVIEW_DEPTH) return Array.isArray(value) ? '[…]' : '{…}';
  if (visited.has(value)) return '"[Circular]"';

  visited.add(value);
  let preview;
  if (Array.isArray(value)) {
    const items = value.slice(0, MAX_PREVIEW_ITEMS).map(item =>
      stringifyPreview(item, depth + 1, visited)
    );
    if (value.length > MAX_PREVIEW_ITEMS) items.push(`"… ${value.length - MAX_PREVIEW_ITEMS} more"`);
    preview = `[${items.join(', ')}]`;
  } else {
    const keys = Object.keys(value);
    const entries = keys.slice(0, MAX_PREVIEW_ITEMS).map(key =>
      `${JSON.stringify(key)}: ${stringifyPreview(value[key], depth + 1, visited)}`
    );
    if (keys.length > MAX_PREVIEW_ITEMS) {
      entries.push(`${JSON.stringify('…')}: ${JSON.stringify(`${keys.length - MAX_PREVIEW_ITEMS} more`)}`);
    }
    preview = `{${entries.join(', ')}}`;
  }
  visited.delete(value);
  return preview;
}

function getDisplayRecord(document) {
  if (isRecord(document.rawMongo)) return document.rawMongo;
  return document;
}

export function getVisibleDocumentFields(documents) {
  const allFields = new Set();

  for (const document of documents) {
    const rawMongoAvailable = isRecord(document.rawMongo);
    const record = getDisplayRecord(document);
    for (const key of Object.keys(record)) {
      if (key === '_id') continue;
      if (!rawMongoAvailable && ['text', 'rawMongo', 'metadata'].includes(key)) continue;
      allFields.add(key);
    }
  }

  const fieldPaths = Array.from(allFields);
  return {
    fields: fieldPaths.slice(0, MAX_VISIBLE_DOCUMENT_FIELDS),
    totalFields: fieldPaths.length,
  };
}

export function getDocumentFieldValue(document, field) {
  const record = getDisplayRecord(document);
  return Object.prototype.hasOwnProperty.call(record, field) ? record[field] : undefined;
}

export function formatDocumentFieldValue(value) {
  if (value === undefined) return '—';
  if (value === null) return 'null';

  let formatted;
  if (typeof value === 'string') {
    formatted = value;
  } else if (typeof value === 'number' || typeof value === 'boolean') {
    formatted = String(value);
  } else {
    formatted = stringifyPreview(value);
  }

  if (formatted.length <= MAX_CELL_PREVIEW_LENGTH) return formatted;
  return `${formatted.slice(0, MAX_CELL_PREVIEW_LENGTH - 3)}...`;
}

export function formatRawMongoDocument(rawMongo) {
  if (!isRecord(rawMongo)) return null;
  try {
    return JSON.stringify(rawMongo, (_key, value) => (
      typeof value === 'bigint' ? value.toString() : value
    ), 2);
  } catch {
    return null;
  }
}
