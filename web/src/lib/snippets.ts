// The Console's copy-paste snippets, from their one source (src/data/console-snippets.json),
// filled in with the Tenant's own values. tests/test_web_console_snippets.py checks that
// source against the SDK and the MCP server, so the two can't drift.

import source from "@/data/console-snippets.json";

export type SnippetValues = {
  API_URL: string;
  AGENT_KEY: string;
  PAYER_REF: string;
  WEBHOOK_SECRET: string;
};

export type Snippet = {
  id: string;
  title: string;
  language: string;
  note: string;
  install?: string;
  code: string;
};

export function snippets(values: SnippetValues): Snippet[] {
  return source.snippets.map(({ template, ...rest }) => ({
    ...rest,
    code: template.replace(/\{\{(\w+)\}\}/g, (match, name: string) =>
      name in values ? values[name as keyof SnippetValues] : match,
    ),
  }));
}
