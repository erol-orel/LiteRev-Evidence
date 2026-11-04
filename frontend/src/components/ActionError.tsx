/** Why a write failed, said next to the button that launched it (see `lib/useAction`). It
 *  replaces the `alert()` that stopped the page and the error that went to the console. */
export function ActionError({ error, className = "" }: { error: string | null | undefined; className?: string }) {
  if (!error) return null;
  return (
    <span role="alert" className={`text-[11px] leading-4 text-rose-300 ${className}`}>
      {error}
    </span>
  );
}
