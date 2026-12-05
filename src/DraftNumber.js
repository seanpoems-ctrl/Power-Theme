import { useState } from "react";

// Number box that keeps what you are typing while it has focus. The old boxes stored the parsed value on every key, so clearing one saved 0, put the "0"
// straight back and typing 5 gave "05". While editing, `draft` (the raw text) is shown; on blur the stored value is shown again.
// `onValue(x)` gets the parsed number on every keystroke (NaN while the box is empty, which callers turn into their default).
export default function DraftNumber({ value, onValue, ...rest }) {
  const [draft, setDraft] = useState(null);
  return (
    <input type="number" {...rest} value={draft ?? value}
      onChange={e => { setDraft(e.target.value); onValue(parseFloat(e.target.value)); }}
      onBlur={() => setDraft(null)} />
  );
}
