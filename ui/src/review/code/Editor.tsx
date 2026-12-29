import { defaultKeymap, history, historyKeymap, indentWithTab } from "@codemirror/commands";
import { python } from "@codemirror/lang-python";
import { sql, StandardSQL } from "@codemirror/lang-sql";
import { yaml } from "@codemirror/lang-yaml";
import { bracketMatching, HighlightStyle, indentOnInput, syntaxHighlighting } from "@codemirror/language";
import { unifiedMergeView } from "@codemirror/merge";
import { highlightSelectionMatches, search, searchKeymap } from "@codemirror/search";
import { EditorState, type Extension, StateField } from "@codemirror/state";
import { Decoration, type DecorationSet, drawSelection, EditorView, highlightActiveLine, highlightActiveLineGutter, keymap, lineNumbers, WidgetType } from "@codemirror/view";
import { tags } from "@lezer/highlight";
import { useEffect, useRef } from "react";
import type { Language } from "./files";

export interface Mark {
  line: number;
  text: string;
}

interface Props {
  text: string;
  against?: string;
  language: Language;
  firstLine: number;
  readOnly: boolean;
  label: string;
  marks: Mark[];
  reveal?: number;
  onChange?: (text: string) => void;
}

const colours = HighlightStyle.define([
  { tag: [tags.keyword, tags.operatorKeyword, tags.modifier], color: "#c9a0dc" },
  { tag: [tags.string, tags.special(tags.string)], color: "#d7a37f" },
  { tag: [tags.number, tags.bool, tags.null], color: "#b9d3a4" },
  { tag: [tags.comment, tags.meta], color: "#8f9b86" },
  { tag: [tags.typeName, tags.className, tags.standard(tags.name)], color: "#a5cdb9" },
  { tag: [tags.propertyName, tags.definition(tags.propertyName)], color: "#dcd3a6" },
  { tag: [tags.function(tags.variableName), tags.function(tags.propertyName)], color: "#e0d79f" },
]);

const look = EditorView.theme(
  {
    "&": { height: "100%", color: "var(--ink)", backgroundColor: "var(--code)", fontSize: "0.964rem" },
    "&.cm-focused": { outline: "none" },
    ".cm-scroller": { fontFamily: "var(--mono)", lineHeight: "1.65" },
    ".cm-content": { padding: "10px 0", caretColor: "var(--ink)" },
    ".cm-line": { padding: "0 16px 0 12px" },
    ".cm-gutters": { backgroundColor: "var(--code)", color: "#858585", border: "none" },
    ".cm-lineNumbers .cm-gutterElement": { minWidth: "46px", padding: "0 10px 0 8px" },
    ".cm-activeLine": { backgroundColor: "rgb(255 255 255 / 4%)" },
    ".cm-activeLineGutter": { backgroundColor: "transparent", color: "var(--ink)" },
    ".cm-cursor": { borderLeftColor: "var(--ink)" },
    "&.cm-focused > .cm-scroller > .cm-selectionLayer .cm-selectionBackground, .cm-selectionBackground": { backgroundColor: "#4a4f55" },
    ".cm-selectionMatch": { backgroundColor: "#3a3d40" },
    ".cm-matchingBracket": { backgroundColor: "#4b4b4b", outline: "1px solid #6b6b6b" },
    ".cm-changedLine": { backgroundColor: "#233128 !important" },
    ".cm-changedText": { background: "#2c4634 !important" },
    ".cm-deletedChunk": { backgroundColor: "#3a2523", padding: "0 0 0 12px" },
    ".cm-deletedChunk .cm-deletedText": { background: "#5f322e" },
    ".cm-changeGutter": { width: "4px", paddingLeft: "0" },
    ".cm-changedLineGutter": { background: "#6fbf88" },
    ".cm-deletedLineGutter": { background: "#d97b70" },
    ".cm-panels": { backgroundColor: "var(--surface)", color: "var(--ink)", borderColor: "var(--line)" },
    ".cm-textfield": { minHeight: "0", backgroundColor: "var(--canvas)", border: "1px solid var(--line-strong)", fontSize: "1em" },
    ".cm-button": { backgroundImage: "none", backgroundColor: "var(--raised)", border: "1px solid var(--line-strong)", color: "var(--ink)" },
    ".cm-mark": { margin: "2px 16px 6px 12px", padding: "5px 11px", borderLeft: "3px solid var(--bad)", backgroundColor: "var(--bad-wash)", color: "var(--ink)", fontFamily: "var(--font)", whiteSpace: "normal" },
    ".cm-marked": { backgroundColor: "rgb(242 163 154 / 9%)" },
  },
  { dark: true },
);

class Remark extends WidgetType {
  constructor(readonly text: string) {
    super();
  }
  eq(other: Remark) {
    return other.text === this.text;
  }
  toDOM() {
    const box = document.createElement("div");
    box.className = "cm-mark";
    box.textContent = this.text;
    return box;
  }
}

function remarks(marks: Mark[]): Extension {
  const place = (state: EditorState): DecorationSet =>
    Decoration.set(
      marks
        .filter((m) => m.line >= 1 && m.line <= state.doc.lines)
        .sort((a, b) => a.line - b.line)
        .flatMap((m) => {
          const line = state.doc.line(m.line);
          return [Decoration.line({ class: "cm-marked" }).range(line.from), Decoration.widget({ widget: new Remark(m.text), block: true, side: 1 }).range(line.to)];
        }),
    );
  return StateField.define<DecorationSet>({
    create: place,
    update: (set, change) => (change.docChanged ? set.map(change.changes) : set),
    provide: (field) => EditorView.decorations.from(field),
  });
}

const LANGUAGES: Record<Language, () => Extension> = {
  sql: () => sql({ dialect: StandardSQL }),
  python,
  yaml,
  text: () => [],
};

export default function Editor({ text, against, language, firstLine, readOnly, label, marks, reveal, onChange }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const view = useRef<EditorView | null>(null);
  const changed = useRef(onChange);
  const latest = useRef(text);
  changed.current = onChange;
  latest.current = text;
  const remarked = JSON.stringify(marks);
  useEffect(() => {
    if (!host.current) return;
    const editor = new EditorView({
      parent: host.current,
      state: EditorState.create({
        doc: latest.current,
        extensions: [
          lineNumbers({ formatNumber: (n) => String(n + firstLine - 1) }),
          highlightActiveLine(),
          highlightActiveLineGutter(),
          drawSelection(),
          history(),
          indentOnInput(),
          bracketMatching(),
          highlightSelectionMatches(),
          search({ top: true }),
          keymap.of([...defaultKeymap, ...historyKeymap, ...searchKeymap, ...(readOnly ? [] : [indentWithTab])]),
          LANGUAGES[language](),
          syntaxHighlighting(colours),
          look,
          EditorState.readOnly.of(readOnly),
          EditorView.contentAttributes.of({ "aria-label": label, "aria-readonly": String(readOnly), spellcheck: "false" }),
          remarks(JSON.parse(remarked) as Mark[]),
          ...(against === undefined ? [] : [unifiedMergeView({ original: against, mergeControls: false, gutter: true, highlightChanges: true })]),
          EditorView.updateListener.of((update) => {
            if (update.docChanged) changed.current?.(update.state.doc.toString());
          }),
        ],
      }),
    });
    view.current = editor;
    if (reveal && reveal <= editor.state.doc.lines)
      editor.requestMeasure({
        read: (v) => v.lineBlockAt(v.state.doc.line(reveal).from).top - v.scrollDOM.clientHeight / 2,
        write: (top, v) => {
          v.scrollDOM.scrollTop = Math.max(0, top);
        },
      });
    return () => {
      view.current = null;
      editor.destroy();
    };
  }, [against, language, firstLine, readOnly, label, remarked, reveal]);
  useEffect(() => {
    const editor = view.current;
    if (editor && editor.state.doc.toString() !== text) editor.dispatch({ changes: { from: 0, to: editor.state.doc.length, insert: text } });
  }, [text]);
  return <div className="editor" ref={host} />;
}
