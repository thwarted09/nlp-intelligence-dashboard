import type { MongoDocument } from '../../types/dataset';

export const MAX_VISIBLE_DOCUMENT_FIELDS: number;
export const MAX_CELL_PREVIEW_LENGTH: number;
export function getVisibleDocumentFields(documents: readonly MongoDocument[]): {
  fields: string[];
  totalFields: number;
};
export function getDocumentFieldValue(document: MongoDocument, field: string): unknown;
export function formatDocumentFieldValue(value: unknown): string;
export function formatRawMongoDocument(rawMongo: Record<string, unknown> | null | undefined): string | null;
