'use strict';

// markdown-it escapes raw HTML. Images show their alt text without fetching remote resources.
const aiMarkdown = globalThis.markdownit({html:false, maxNesting:20});
aiMarkdown.validateLink = url => /^(https?:\/\/|mailto:)/i.test(url);
aiMarkdown.renderer.rules.image = (tokens, index) => aiMarkdown.utils.escapeHtml(tokens[index].content);
aiMarkdown.renderer.rules.link_open = (tokens, index, options, env, renderer) => {
  tokens[index].attrSet('target', '_blank');
  tokens[index].attrSet('rel', 'noopener noreferrer');
  return renderer.renderToken(tokens, index, options);
};
aiMarkdown.renderer.rules.workdesk_task = (tokens, index) => {
  const status = tokens[index].content;
  if (status === '-') return '<span class="ai-task-progress" role="img" aria-label="In progress">−</span> ';
  return status.toLowerCase() === 'x'
    ? '<input type="checkbox" aria-label="Completed" disabled checked> '
    : '<input type="checkbox" aria-label="Not started" disabled> ';
};
aiMarkdown.core.ruler.after('inline', 'workdesk_task_list', state => {
  for (const [index, token] of state.tokens.entries()) {
    if (token.type !== 'inline' || state.tokens[index - 2]?.type !== 'list_item_open') continue;
    const first = token.children?.[0];
    const mark = first?.type === 'text' && /^\[([ xX-])\][ \t]+/.exec(first.content);
    if (!mark) continue;
    first.content = first.content.slice(mark[0].length);
    const checkbox = new state.Token('workdesk_task', '', 0);
    checkbox.content = mark[1];
    token.children.unshift(checkbox);
  }
});

function aiMessageMarkdown(text) {
  const source = text.trim();
  if (/^[\[{]/.test(source)) {
    try {
      JSON.parse(source);
      return null;
    } catch (_) { /* Brackets can also start Markdown links and checklists. */ }
  }
  if (/^<(?:!doctype|\/?[a-z][\w:-]*(?:\s|\/?>))/i.test(source) ||
      /^---\s*\r?\n[\w.-]+[ \t]*:/.test(source)) return null;

  const env = {};
  const tokens = aiMarkdown.parse(text, env);
  const codeOnly = tokens.length === 1 && ['fence', 'code_block'].includes(tokens[0].type);
  if (codeOnly && tokens[0].type === 'fence' && /^(?:markdown|md)(?:\s|$)/i.test(tokens[0].info.trim())) {
    return {html:aiMarkdown.render(tokens[0].content, env), switchable:true};
  }
  const formatted = tokens.some(token => token.type === 'inline'
    ? token.children.some(child => !['text', 'softbreak', 'hardbreak'].includes(child.type))
    : !['paragraph_open', 'paragraph_close'].includes(token.type));
  return formatted ? {html:aiMarkdown.renderer.render(tokens, aiMarkdown.options, env), switchable:!codeOnly} : null;
}
