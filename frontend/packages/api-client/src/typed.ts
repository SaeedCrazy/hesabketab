import type { paths } from './generated/schema.d.ts'

/**
 * نوع‌های کلاینت. `Client` خود openapi-fetch نوع‌های برنددار (`Uuid`، `Amount`، `IsoDate`) را مثل شیء باز می‌کند و پاسخ به
 * هیچ‌جا داده نمی‌شد؛ پس مسیرها این‌جا مستقیم از قرارداد خوانده می‌شوند. پاسخ خطا پرتاب می‌شود، پس `data` همیشه پاسخ موفق است.
 */
type Method = 'get' | 'put' | 'post' | 'patch' | 'delete'

interface Operation {
  readonly responses: object
}

export type PathsOf<Paths, M extends Method> = {
  [P in keyof Paths]: Paths[P] extends { readonly [K in M]: Operation } ? P : never
}[keyof Paths]

type OperationOf<Paths, P extends keyof Paths, M extends Method> = Paths[P] extends { readonly [K in M]: infer O }
  ? O
  : never

type ContentOf<T> = T extends { content: infer C } ? C[keyof C] : undefined

type SuccessOf<O> = O extends { responses: infer R } ? ContentOf<R[keyof R & (200 | 201 | 202 | 204)]> : never

type ParamsOf<O> = O extends { parameters: infer P }
  ? Record<string, never> extends P
    ? { readonly params?: P }
    : { readonly params: P }
  : { readonly params?: never }

type BodyOf<O> = O extends { requestBody: infer B }
  ? { readonly body: ContentOf<B> }
  : O extends { requestBody?: infer B }
    ? [NonNullable<B>] extends [never]
      ? { readonly body?: never }
      : { readonly body?: ContentOf<NonNullable<B>> }
    : { readonly body?: never }

type InitOf<O> = ParamsOf<O> &
  BodyOf<O> & {
    readonly headers?: Readonly<Record<string, string>>
    readonly signal?: AbortSignal
  }

/** فایل دودویی؛ قرارداد آن را رشته می‌نامد (`format: binary`)، پس نوع پاسخ را همین گزینه تعیین می‌کند */
interface AsFile {
  readonly parseAs: 'blob'
}

export interface Answer<T> {
  readonly data: T
  readonly response: Response
}

interface Call<Paths, M extends Method> {
  <P extends PathsOf<Paths, M>, O extends OperationOf<Paths, P, M>>(
    path: P,
    init: InitOf<O> & AsFile,
  ): Promise<Answer<Blob>>
  <P extends PathsOf<Paths, M>, O extends OperationOf<Paths, P, M>>(
    path: P,
    ...init: Partial<InitOf<O>> extends InitOf<O> ? [init?: InitOf<O>] : [init: InitOf<O>]
  ): Promise<Answer<SuccessOf<O>>>
}

export interface HkClient<Paths = paths> {
  readonly GET: Call<Paths, 'get'>
  readonly PUT: Call<Paths, 'put'>
  readonly POST: Call<Paths, 'post'>
  readonly PATCH: Call<Paths, 'patch'>
  readonly DELETE: Call<Paths, 'delete'>
}
