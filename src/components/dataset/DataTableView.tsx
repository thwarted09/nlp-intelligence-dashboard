import React from 'react';
import type { MongoDocument } from '../../types/dataset';
import { AlertCircle, CheckCircle2, CheckSquare, Eye, Square } from 'lucide-react';
import {
  formatDocumentFieldValue,
  getDocumentFieldValue,
  getVisibleDocumentFields,
} from './documentInspection.js';

interface DataTableViewProps {
  documents: MongoDocument[];
  onInspectDoc: (doc: MongoDocument) => void;
  selectedDocIds: string[];
  onToggleDocSelect: (docId: string) => void;
  onSelectAll: () => void;
  onDeselectAll: () => void;
  selectedTextField: string;
  textFieldMode: 'auto' | 'manual';
}

export const DataTableView: React.FC<DataTableViewProps> = ({
  documents,
  onInspectDoc,
  selectedDocIds,
  onToggleDocSelect,
  onSelectAll,
  onDeselectAll,
  selectedTextField,
  textFieldMode,
}) => {
  const { fields, totalFields } = React.useMemo(
    () => getVisibleDocumentFields(documents),
    [documents]
  );
  const allVisibleSelected = documents.length > 0 && documents.every(d => selectedDocIds.includes(d._id));
  const someSelected = documents.some(d => selectedDocIds.includes(d._id));
  const selectedFieldLabel = textFieldMode === 'manual'
    ? selectedTextField || 'No field selected'
    : 'Automatic detection';

  if (documents.length === 0) {
    return (
      <div className="rounded-xl border border-slate-800 bg-slate-900/40 p-12 text-center">
        <AlertCircle className="mx-auto mb-2 h-8 w-8 text-slate-500" />
        <h4 className="text-sm font-semibold text-slate-300">No documents match current filters</h4>
        <p className="mt-1 text-xs text-slate-500">Try resetting the keyword search or selecting more records.</p>
      </div>
    );
  }

  return (
    <div className="overflow-hidden rounded-xl border border-slate-800 bg-slate-900/40 shadow-sm">
      <div className="border-b border-slate-800 px-4 py-2 text-[11px] text-slate-400">
        Original MongoDB fields are shown separately from the extracted NLP input. NLP processing results appear in the Results view after a run.
        {totalFields > fields.length && (
          <span className="ml-1 text-slate-500">
            Showing {fields.length} of {totalFields} fields; inspect a document to view all fields.
          </span>
        )}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs text-slate-300">
          <thead className="border-b border-slate-800 bg-slate-950/90 font-mono text-[11px] uppercase tracking-wider text-slate-400">
            <tr>
              <th className="w-10 px-3 py-3 text-center">
                <button
                  type="button"
                  onClick={allVisibleSelected ? onDeselectAll : onSelectAll}
                  className="cursor-pointer text-slate-400 transition-colors hover:text-cyan-400"
                  title={allVisibleSelected ? 'Deselect all visible records' : 'Select all visible records for NLP activity'}
                >
                  {allVisibleSelected ? (
                    <CheckSquare className="h-4 w-4 text-cyan-400" />
                  ) : someSelected ? (
                    <span className="flex h-4 w-4 items-center justify-center rounded border border-cyan-400 bg-cyan-950/80">
                      <span className="h-2 w-2 rounded-sm bg-cyan-400" />
                    </span>
                  ) : (
                    <Square className="h-4 w-4 text-slate-600" />
                  )}
                </button>
              </th>
              <th className="w-20 px-3 py-3">Document</th>
              {fields.map(field => (
                <th key={field} className="max-w-52 px-4 py-3 normal-case" title={field}>
                  <span className="block truncate">Original: {field}</span>
                </th>
              ))}
              {fields.length === 0 && (
                <th className="px-4 py-3 normal-case">Original document fields</th>
              )}
              <th className="min-w-64 px-4 py-3 normal-case">
                <span className="block">Extracted NLP input</span>
                <span className="mt-1 block font-sans text-[10px] normal-case text-slate-500">
                  Source field: {selectedFieldLabel}
                </span>
              </th>
              <th className="w-20 px-4 py-3 text-right">Inspect</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-slate-800/60 font-sans">
            {documents.map((doc, idx) => {
              const isSelected = selectedDocIds.includes(doc._id);
              return (
                <tr
                  key={doc._id}
                  onClick={() => onToggleDocSelect(doc._id)}
                  className={`cursor-pointer transition-colors ${
                    isSelected ? 'border-l-2 border-l-cyan-400 bg-cyan-950/30' : 'hover:bg-slate-800/40'
                  }`}
                >
                  <td className="px-3 py-3.5 text-center" onClick={e => e.stopPropagation()}>
                    <button
                      type="button"
                      onClick={() => onToggleDocSelect(doc._id)}
                      className="cursor-pointer text-slate-400 hover:text-cyan-400"
                      aria-label={isSelected ? 'Deselect document' : 'Select document'}
                    >
                      {isSelected ? (
                        <CheckSquare className="h-4 w-4 text-cyan-400" />
                      ) : (
                        <Square className="h-4 w-4 text-slate-600 hover:text-slate-400" />
                      )}
                    </button>
                  </td>
                  <td className="px-3 py-3.5 font-mono text-[11px] text-slate-400" title={doc._id}>
                    <span className="block max-w-20 truncate">{doc._id || `#${idx + 1}`}</span>
                    {isSelected && (
                      <span className="mt-1 inline-flex items-center gap-1 text-[9px] font-bold text-cyan-300">
                        <CheckCircle2 className="h-2.5 w-2.5 text-cyan-400" />
                        Selected
                      </span>
                    )}
                  </td>
                  {fields.map(field => {
                    const value = formatDocumentFieldValue(getDocumentFieldValue(doc, field));
                    return (
                      <td key={field} className="max-w-52 px-4 py-3.5 align-top">
                        <span className="block max-w-52 truncate text-slate-300" title={value}>
                          {value}
                        </span>
                      </td>
                    );
                  })}
                  {fields.length === 0 && (
                    <td className="px-4 py-3.5 text-slate-500">No original fields were returned</td>
                  )}
                  <td className="max-w-lg px-4 py-3.5 align-top">
                    <p className="line-clamp-2 leading-relaxed text-slate-300">
                      {formatDocumentFieldValue(doc.text)}
                    </p>
                  </td>
                  <td className="px-4 py-3.5 text-right" onClick={e => e.stopPropagation()}>
                    <button
                      type="button"
                      onClick={() => onInspectDoc(doc)}
                      className="rounded-lg border border-slate-800 p-1.5 text-slate-400 transition-colors hover:bg-slate-800 hover:text-cyan-400"
                      title="Inspect the complete original MongoDB document and extracted text"
                      aria-label="Inspect document"
                    >
                      <Eye className="h-4 w-4" />
                    </button>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </div>
  );
};
