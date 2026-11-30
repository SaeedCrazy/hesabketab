import type { Rule } from 'eslint'
import { classTokens, utilityOf } from './class-tokens.ts'

interface TemplateServices {
  defineTemplateBodyVisitor?: (
    templateVisitor: Rule.RuleListener,
    scriptVisitor?: Rule.RuleListener,
  ) => Rule.RuleListener
}

/**
 * hk/no-bare-outline-none — `outline-none` بدون حلقهٔ جایگزین `focus-visible:` ممنوع است (۰۱ §۵-۲۳-۱۰).
 */
const rule: Rule.RuleModule = {
  meta: {
    type: 'problem',
    docs: { description: 'disallow outline-none without a focus-visible replacement' },
    schema: [],
    messages: {
      bare: '«outline-none» بدون حلقهٔ «focus-visible:» جایگزین، فوکوس صفحه‌کلید را نامرئی می‌کند (۰۱ §۵-۲۳-۱۰).',
    },
  },
  create(context) {
    const check = (node: Rule.Node, value: string) => {
      const tokens = classTokens(value)
      if (!tokens.some((t) => utilityOf(t) === 'outline-none' || utilityOf(t) === 'outline-hidden')) return
      if (tokens.some((t) => t.startsWith('focus-visible:') && /(ring|outline)/u.test(t))) return
      context.report({ node, messageId: 'bare' })
    }
    const services = context.sourceCode.parserServices as TemplateServices | undefined
    if (!services?.defineTemplateBodyVisitor) return {}
    return services.defineTemplateBodyVisitor({
      "VAttribute[directive=false][key.name='class']"(node: Rule.Node & { value: { value: string } | null }) {
        if (node.value) check(node, node.value.value)
      },
    } as unknown as Rule.RuleListener)
  },
}

export default rule
