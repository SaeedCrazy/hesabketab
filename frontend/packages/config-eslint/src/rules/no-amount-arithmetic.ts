import type { Rule } from 'eslint'

/** کمینهٔ API کامپایلر TypeScript که این قاعده لازم دارد (بی import مستقیم typescript) */
interface TsType {
  isUnion(): boolean
  isIntersection(): boolean
  types?: TsType[]
  getProperty(name: string): unknown
  isStringLiteral(): boolean
  value?: unknown
}
interface TsChecker {
  getTypeAtLocation(node: unknown): TsType
  getTypeOfSymbol(symbol: unknown): TsType
}
interface TypedServices {
  program?: { getTypeChecker(): TsChecker } | null
  esTreeNodeToTSNodeMap?: { get(node: unknown): unknown }
}

const ARITHMETIC = new Set(['+', '-', '*', '/', '%', '**', '<', '>', '<=', '>='])
const EQUALITY = new Set(['===', '!==', '==', '!='])
const FLOAT_CONVERTERS = new Set(['Number', 'parseFloat', 'parseInt'])

/**
 * hk/no-amount-arithmetic — هیچ عملگر حسابی یا مقایسهٔ ترتیبی روی نوع برنددار `Amount` (رشتهٔ دهدهی) مجاز نیست و
 * هیچ تبدیل به `number` (Number، parseFloat، parseInt، + یکانی) هم. حساب فقط با `@hk/money` (D-29، ۰۱ §۵-۲۳-۸).
 * قاعده به اطلاعات نوع (typescript-eslint projectService) نیاز دارد و بی آن خطای پیکربندی می‌دهد.
 */
const rule: Rule.RuleModule = {
  meta: {
    type: 'problem',
    docs: { description: 'disallow arithmetic, ordering and float conversion on the branded Amount type' },
    schema: [],
    messages: {
      arithmetic: 'عملگر «{{op}}» روی Amount ممنوع است؛ از add/sub/mul/compare در @hk/money استفاده کنید (D-29).',
      float: 'تبدیل Amount به number با «{{fn}}» دقت را از بین می‌برد؛ مبلغ همیشه رشتهٔ دهدهی می‌ماند (D-29).',
      equality:
        'مقایسهٔ «{{op}}» دو Amount رشته‌ای است («10» ≠ «10.00»)؛ از equals یا compare در @hk/money استفاده کنید (D-29).',
      untyped: 'hk/no-amount-arithmetic به اطلاعات نوع نیاز دارد (parserOptions.projectService).',
    },
  },
  create(context) {
    const services = context.sourceCode.parserServices as TypedServices | undefined
    const program = services?.program
    const map = services?.esTreeNodeToTSNodeMap
    if (!program || !map) {
      return {
        Program(node) {
          context.report({ node, messageId: 'untyped' })
        },
      }
    }
    const checker = program.getTypeChecker()
    const isAmountType = (type: TsType, depth = 0): boolean => {
      if (depth > 4) return false
      if (type.isUnion() || type.isIntersection()) {
        if ((type.types ?? []).some((t) => isAmountType(t, depth + 1))) return true
      }
      const brand = type.getProperty('__brand')
      if (!brand) return false
      const brandType = checker.getTypeOfSymbol(brand)
      return brandType.isStringLiteral() && brandType.value === 'Amount'
    }
    const isAmount = (node: unknown): boolean => {
      const tsNode = map.get(node)
      return tsNode ? isAmountType(checker.getTypeAtLocation(tsNode)) : false
    }
    return {
      BinaryExpression(node) {
        if (ARITHMETIC.has(node.operator) && (isAmount(node.left) || isAmount(node.right))) {
          context.report({ node, messageId: 'arithmetic', data: { op: node.operator } })
        } else if (EQUALITY.has(node.operator) && isAmount(node.left) && isAmount(node.right)) {
          context.report({ node, messageId: 'equality', data: { op: node.operator } })
        }
      },
      AssignmentExpression(node) {
        if (node.operator !== '=' && node.operator !== '??=' && node.operator !== '||=' && node.operator !== '&&=') {
          if (isAmount(node.left) || isAmount(node.right)) {
            context.report({ node, messageId: 'arithmetic', data: { op: node.operator } })
          }
        }
      },
      UpdateExpression(node) {
        if (isAmount(node.argument)) context.report({ node, messageId: 'arithmetic', data: { op: node.operator } })
      },
      UnaryExpression(node) {
        if ((node.operator === '-' || node.operator === '+') && isAmount(node.argument)) {
          context.report({
            node,
            messageId: node.operator === '+' ? 'float' : 'arithmetic',
            data: { op: node.operator, fn: '+' },
          })
        }
      },
      CallExpression(node) {
        const callee = node.callee
        const name =
          callee.type === 'Identifier'
            ? callee.name
            : callee.type === 'MemberExpression' &&
                callee.property.type === 'Identifier' &&
                callee.object.type === 'Identifier' &&
                (callee.object.name === 'Number' || callee.object.name === 'Math')
              ? callee.object.name === 'Number'
                ? callee.property.name
                : 'Math'
              : null
        if (!name) return
        if ((FLOAT_CONVERTERS.has(name) || name === 'Math') && node.arguments.some((a) => isAmount(a))) {
          context.report({ node, messageId: 'float', data: { fn: name } })
        }
      },
    }
  },
}

export default rule
