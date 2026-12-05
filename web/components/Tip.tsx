// A small "i" that explains on hover. Use instead of a sentence of help text.
export default function Tip({ t }: { t: string }) {
  return <span className="tip" tabIndex={0} data-tip={t} aria-label={t}>i</span>;
}
