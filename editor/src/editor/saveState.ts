/** What the top bar's save indicator shows. The canvas reports it. */
export type SaveState =
  | { kind: 'idle' }
  | { kind: 'unsaved' }
  | { kind: 'saving' }
  | { kind: 'saved'; at: Date }
  | { kind: 'error'; message: string };

export function saveStateText(s: SaveState): string {
  switch (s.kind) {
    case 'idle':
      return '';
    case 'unsaved':
      return 'Unsaved changes';
    case 'saving':
      return 'Saving…';
    case 'saved':
      return `Saved at ${s.at.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' })}`;
    case 'error':
      return s.message;
  }
}
