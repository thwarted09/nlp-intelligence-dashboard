import React from 'react';
import type { MongoDocument } from '../../types/dataset';
import { X, Copy, Check, FileJson } from 'lucide-react';
import { formatRawMongoDocument } from './documentInspection.js';

interface DocumentJsonViewerProps {
  document: MongoDocument | null;
  selectedTextField?: string;
  textFieldMode?: 'auto' | 'manual';
  onClose: () => void;
}

export const DocumentJsonViewer: React.FC<DocumentJsonViewerProps> = ({
  document,
  selectedTextField = '',
  textFieldMode = 'auto',
  onClose,
}) => {
  const [copied, setCopied] = React.useState(false);
  const [copyError, setCopyError] = React.useState('');

  if (!document) return null;

  const originalJson = formatRawMongoDocument(document.rawMongo);
  const hasRawMongo = document.rawMongo !== undefined && document.rawMongo !== null;
  const fieldLabel = textFieldMode === 'manual'
    ? selectedTextField || 'No field selected'
    : 'Automatic detection';

  const handleCopy = async () => {
    if (!originalJson) return;
    try {
      await navigator.clipboard.writeText(originalJson);
      setCopied(true);
      setCopyError('');
      setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopyError('Could not copy the original document to the clipboard.');
    }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-sm animate-in fade-in">
      <div className="relative flex max-h-[90vh] w-full max-w-4xl flex-col rounded-2xl border border-slate-700 bg-slate-900 shadow-2xl">
        <div className="flex items-center justify-between border-b border-slate-800 px-6 py-4">
          <div className="flex items-center gap-3">
            <div className="rounded-lg border border-cyan-800/40 bg-cyan-950 p-2 text-cyan-400">
              <FileJson className="h-5 w-5" />
            </div>
            <div>
              <h3 className="text-sm font-semibold text-white">Document Inspector</h3>
              <p className="font-mono text-xs text-slate-400">_id: {document._id}</p>
            </div>
          </div>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={handleCopy}
              disabled={!originalJson}
              className="flex items-center gap-1.5 rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs text-slate-200 hover:bg-slate-700 disabled:cursor-not-allowed disabled:opacity-50"
              title={originalJson ? 'Copy the original MongoDB document' : 'No serializable original document is available'}
            >
              {copied ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
              <span>{copied ? 'Copied' : 'Copy original JSON'}</span>
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-lg p-1.5 text-slate-400 hover:bg-slate-800 hover:text-white"
              aria-label="Close document inspector"
            >
              <X className="h-5 w-5" />
            </button>
          </div>
        </div>

        <div className="flex-1 space-y-5 overflow-auto p-6">
          <section aria-label="Original MongoDB document">
            <h4 className="mb-2 text-xs font-bold uppercase tracking-wider text-slate-300">
              Original MongoDB document
            </h4>
            {originalJson ? (
              <pre className="max-h-[45vh] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-slate-800 bg-slate-950/70 p-4 font-mono text-xs leading-relaxed text-slate-300">
                {originalJson}
              </pre>
            ) : (
              <p className="rounded-lg border border-slate-800 bg-slate-950/70 p-4 text-xs text-slate-400">
                {hasRawMongo
                  ? 'The original document could not be formatted for display.'
                  : 'No original MongoDB document was returned for this record (rawMongo is missing).'}
              </p>
            )}
          </section>

          <section aria-label="Extracted NLP input">
            <h4 className="mb-1 text-xs font-bold uppercase tracking-wider text-slate-300">
              Extracted NLP input
            </h4>
            <p className="mb-2 font-mono text-[11px] text-cyan-400">Source field: {fieldLabel}</p>
            <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-lg border border-slate-800 bg-slate-950/70 p-4 font-mono text-xs leading-relaxed text-slate-300">
              {document.text || 'No text was extracted from the selected field.'}
            </pre>
          </section>

          <section aria-label="NLP processing results">
            <h4 className="mb-1 text-xs font-bold uppercase tracking-wider text-slate-300">
              NLP processing results
            </h4>
            <p className="text-xs text-slate-400">
              Processing results are separate from the original document and extracted input. Run the pipeline to view them in Results.
            </p>
          </section>
          {copyError && <p role="alert" className="text-xs text-rose-400">{copyError}</p>}
        </div>
      </div>
    </div>
  );
};
