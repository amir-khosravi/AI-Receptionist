/** Model output as text: paragraphs, "-" lists and **bold**. Never HTML, whatever the model writes. */
export function Rich({ text }: { text: string }) {
  return text
    .trim()
    .split(/\n{2,}/)
    .map((block, index) => {
      const lines = block.split("\n");
      if (lines.every((line) => /^\s*[-*•] /.test(line)))
        return (
          <ul key={index}>
            {lines.map((line, n) => (
              <li key={n}>{bold(line.replace(/^\s*[-*•] /, ""))}</li>
            ))}
          </ul>
        );
      return <p key={index}>{bold(block)}</p>;
    });
}

function bold(text: string) {
  return text.split(/\*\*(.+?)\*\*/).map((part, index) => (index % 2 ? <b key={index}>{part}</b> : part));
}
