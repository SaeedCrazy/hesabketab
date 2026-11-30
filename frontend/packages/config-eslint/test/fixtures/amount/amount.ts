export type Amount = string & { readonly __brand: 'Amount' }
export declare function add(a: Amount, b: Amount): Amount
export declare function compare(a: Amount, b: Amount): -1 | 0 | 1
