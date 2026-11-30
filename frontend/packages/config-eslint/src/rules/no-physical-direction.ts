import type { Rule } from 'eslint'
import { classTokens, looksLikeClassList, physicalHit } from './class-tokens.ts'

type Node = Rule.Node & { value?: unknown }

interface TemplateServices {
  defineTemplateBodyVisitor?: (
    templateVisitor: Rule.RuleListener,
    scriptVisitor?: Rule.RuleListener,
  ) => Rule.RuleListener
}

/**
 * hk/no-physical-direction — utility فیزیکی Tailwind (ml-*، pr-*، left-*، text-right، border-l، …) ممنوع است؛
 * نسخهٔ منطقی (ms-*، pe-*، start-*، text-end، border-s، …) لازم است (۰۱ §۵-۲۳-۶).
 * قالب Vue: هر `class` ایستا و هر رشتهٔ درون `:class`. اسکریپت: رشتهٔ شبیه فهرست کلاس که utility پسونددار دارد.
 */
const rule: Rule.RuleModule = {
  meta: {
    type: 'problem',
    docs: { description: 'disallow physical (left/right) Tailwind utilities; use logical ones for RTL' },
    schema: [],
    messages: {
      physical: 'utility فیزیکی «{{token}}» در RTL برعکس می‌شود؛ از «{{suggestion}}» استفاده کنید (۰۱ §۵-۲۳-۶).',
    },
  },
  create(context) {
    const check = (node: Rule.Node, value: string, inClassContext: boolean) => {
      if (!inClassContext && !looksLikeClassList(value)) return
      for (const token of classTokens(value)) {
        const hit = physicalHit(token)
        if (hit && (inClassContext || hit.hasSuffix)) {
          context.report({ node, messageId: 'physical', data: { token: hit.token, suggestion: hit.suggestion } })
        }
      }
    }
    const scriptVisitor: Rule.RuleListener = {
      Literal(node) {
        if (typeof (node as Node).value === 'string') check(node, (node as Node).value as string, false)
      },
      TemplateElement(node) {
        check(node, node.value.cooked ?? node.value.raw, false)
      },
    }
    const services = context.sourceCode.parserServices as TemplateServices | undefined
    if (!services?.defineTemplateBodyVisitor) return scriptVisitor
    const inClassBinding = "VAttribute[directive=true][key.argument.name='class']"
    const templateVisitor = {
      "VAttribute[directive=false][key.name='class']"(node: Rule.Node & { value: { value: string } | null }) {
        if (node.value) check(node, node.value.value, true)
      },
      [`${inClassBinding} Literal`](node: Node) {
        if (typeof node.value === 'string') check(node, node.value, true)
      },
      [`${inClassBinding} TemplateElement`](node: Rule.Node & { value: { cooked: string | null; raw: string } }) {
        check(node, node.value.cooked ?? node.value.raw, true)
      },
    } as unknown as Rule.RuleListener
    return services.defineTemplateBodyVisitor(templateVisitor, scriptVisitor)
  },
}

export default rule
