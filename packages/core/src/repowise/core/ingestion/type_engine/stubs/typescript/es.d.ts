// What every program has: the declarations whose results are needed to follow a value
// of the repo through the library. A name that is not here counts as one nobody read.

interface Object {
  toString(): string;
  hasOwnProperty(key: string): boolean;
}
declare var Object: ObjectConstructor;
interface ObjectConstructor {
  keys(o: any): string[];
  values<T>(o: Record<string, T>): T[];
  entries<T>(o: Record<string, T>): [string, T][];
  assign<T, U>(target: T, source: U): T & U;
  assign<T, U, V>(target: T, a: U, b: V): T & U & V;
  freeze<T>(o: T): T;
  seal<T>(o: T): T;
}

interface Function {
  name: string;
  length: number;
  toString(): string;
}

interface String {
  readonly length: number;
  charAt(at: number): string;
  charCodeAt(at: number): number;
  codePointAt(at: number): number | undefined;
  at(at: number): string | undefined;
  concat(...strings: string[]): string;
  indexOf(text: string, from?: number): number;
  lastIndexOf(text: string, from?: number): number;
  localeCompare(that: string): number;
  match(pattern: string | RegExp): string[] | null;
  matchAll(pattern: RegExp): IterableIterator<string[]>;
  replace(what: string | RegExp, by: string | ((match: string, ...groups: any[]) => string)): string;
  replaceAll(what: string | RegExp, by: string | ((match: string, ...groups: any[]) => string)): string;
  search(pattern: string | RegExp): number;
  slice(start?: number, end?: number): string;
  split(by: string | RegExp, limit?: number): string[];
  substring(start: number, end?: number): string;
  substr(start: number, length?: number): string;
  toLowerCase(): string;
  toUpperCase(): string;
  toLocaleLowerCase(): string;
  toLocaleUpperCase(): string;
  trim(): string;
  trimStart(): string;
  trimEnd(): string;
  padStart(length: number, fill?: string): string;
  padEnd(length: number, fill?: string): string;
  repeat(count: number): string;
  normalize(form?: string): string;
  startsWith(text: string, at?: number): boolean;
  endsWith(text: string, at?: number): boolean;
  includes(text: string, at?: number): boolean;
  toString(): string;
  valueOf(): string;
}
declare var String: StringConstructor;
interface StringConstructor {
  (value?: any): string;
  fromCharCode(...codes: number[]): string;
  raw(text: any, ...values: any[]): string;
}

interface Number {
  toString(radix?: number): string;
  toFixed(digits?: number): string;
  toPrecision(digits?: number): string;
  toLocaleString(locales?: any, options?: any): string;
  valueOf(): number;
}
declare var Number: NumberConstructor;
interface NumberConstructor {
  (value?: any): number;
  parseInt(text: string, radix?: number): number;
  parseFloat(text: string): number;
  isInteger(value: any): boolean;
  isFinite(value: any): boolean;
  isNaN(value: any): boolean;
}
declare function parseInt(text: string, radix?: number): number;
declare function parseFloat(text: string): number;

interface Boolean {
  valueOf(): boolean;
  toString(): string;
}
declare var Boolean: BooleanConstructor;
interface BooleanConstructor {
  (value?: any): boolean;
}
/** What a function gives whose result is written `x is T`. */
interface Is<T> extends Boolean {}
/** The last parameter of a function type that is written `...rest: T`. */
interface Rest<T> {}
interface BigInt {
  toString(radix?: number): string;
}
interface Symbol {
  toString(): string;
  description: string | undefined;
}

declare class RegExp {
  constructor(pattern: string | RegExp, flags?: string);
  source: string;
  flags: string;
  lastIndex: number;
  test(text: string): boolean;
  exec(text: string): string[] | null;
}

declare class Date {
  constructor(value?: any, month?: number, day?: number, h?: number, m?: number, s?: number, ms?: number);
  static now(): number;
  static parse(text: string): number;
  getTime(): number;
  getFullYear(): number;
  getMonth(): number;
  getDate(): number;
  getDay(): number;
  getHours(): number;
  getMinutes(): number;
  getSeconds(): number;
  toISOString(): string;
  toJSON(): string;
  toString(): string;
  toDateString(): string;
  toLocaleString(locales?: any, options?: any): string;
  toLocaleDateString(locales?: any, options?: any): string;
  toLocaleTimeString(locales?: any, options?: any): string;
}

declare class Error {
  constructor(message?: string, options?: any);
  name: string;
  message: string;
  stack: string | undefined;
  cause: unknown;
  toString(): string;
  static captureStackTrace(target: any, from?: any): void;
}
declare class TypeError extends Error {}
declare class RangeError extends Error {}
declare class SyntaxError extends Error {}
declare class ReferenceError extends Error {}

// -- Collections

interface Iterable<T> {
  [Symbol.iterator](): Iterator<T>;
}
interface Iterator<T> {
  next(value?: any): IteratorResult<T>;
}
interface IteratorResult<T> {
  done: boolean;
  value: T;
}
interface IterableIterator<T> extends Iterable<T> {
  next(value?: any): IteratorResult<T>;
}
interface AsyncIterable<T> {
  [Symbol.asyncIterator](): AsyncIterator<T>;
}
interface AsyncIterator<T> {
  next(value?: any): Promise<IteratorResult<T>>;
}
interface AsyncIterableIterator<T> extends AsyncIterable<T> {
  next(value?: any): Promise<IteratorResult<T>>;
}
interface Generator<T, R = any, N = any> extends Iterable<T> {
  next(value?: N): IteratorResult<T>;
  return(value: R): IteratorResult<T>;
  throw(error: any): IteratorResult<T>;
}
interface AsyncGenerator<T, R = any, N = any> extends AsyncIterable<T> {
  next(value?: N): Promise<IteratorResult<T>>;
  return(value: R): Promise<IteratorResult<T>>;
  throw(error: any): Promise<IteratorResult<T>>;
}

interface Array<T> extends Iterable<T> {
  length: number;
  [at: number]: T;
  at(at: number): T | undefined;
  push(...items: T[]): number;
  pop(): T | undefined;
  shift(): T | undefined;
  unshift(...items: T[]): number;
  concat(...items: any[]): T[];
  join(by?: string): string;
  reverse(): T[];
  slice(start?: number, end?: number): T[];
  splice(start: number, count?: number, ...items: T[]): T[];
  sort(compare?: (a: T, b: T) => number): T[];
  toSorted(compare?: (a: T, b: T) => number): T[];
  toReversed(): T[];
  fill(value: T, start?: number, end?: number): T[];
  indexOf(item: T, from?: number): number;
  lastIndexOf(item: T, from?: number): number;
  includes(item: T, from?: number): boolean;
  every(test: (value: T, index: number, array: T[]) => unknown): boolean;
  some(test: (value: T, index: number, array: T[]) => unknown): boolean;
  forEach(act: (value: T, index: number, array: T[]) => void): void;
  map<U>(make: (value: T, index: number, array: T[]) => U): U[];
  flatMap<U>(make: (value: T, index: number, array: T[]) => U | U[]): U[];
  filter<S>(test: (value: T, index: number, array: T[]) => value is S): S[];
  filter(test: (value: T, index: number, array: T[]) => unknown): T[];
  find<S>(test: (value: T, index: number, array: T[]) => value is S): S | undefined;
  find(test: (value: T, index: number, array: T[]) => unknown): T | undefined;
  findLast(test: (value: T, index: number, array: T[]) => unknown): T | undefined;
  findIndex(test: (value: T, index: number, array: T[]) => unknown): number;
  findLastIndex(test: (value: T, index: number, array: T[]) => unknown): number;
  reduce(join: (held: T, value: T, index: number, array: T[]) => T): T;
  reduce<U>(join: (held: U, value: T, index: number, array: T[]) => U, first: U): U;
  reduceRight<U>(join: (held: U, value: T, index: number, array: T[]) => U, first: U): U;
  flat(depth?: number): any[];
  keys(): IterableIterator<number>;
  values(): IterableIterator<T>;
  entries(): IterableIterator<[number, T]>;
}
interface ReadonlyArray<T> extends Array<T> {}
declare var Array: ArrayConstructor;
interface ArrayConstructor {
  new <T>(length?: number): T[];
  isArray(value: any): value is any[];
  from<T, U>(items: Iterable<T>, make: (value: T, index: number) => U): U[];
  from<T>(items: Iterable<T>): T[];
  of<T>(...items: T[]): T[];
}

declare class Map<K, V> implements Iterable<[K, V]> {
  constructor(entries?: Iterable<[K, V]> | null);
  size: number;
  get(key: K): V | undefined;
  set(key: K, value: V): this;
  has(key: K): boolean;
  delete(key: K): boolean;
  clear(): void;
  forEach(act: (value: V, key: K, map: Map<K, V>) => void): void;
  keys(): IterableIterator<K>;
  values(): IterableIterator<V>;
  entries(): IterableIterator<[K, V]>;
}
interface ReadonlyMap<K, V> extends Map<K, V> {}
declare class WeakMap<K, V> {
  constructor(entries?: Iterable<[K, V]> | null);
  get(key: K): V | undefined;
  set(key: K, value: V): this;
  has(key: K): boolean;
  delete(key: K): boolean;
}
declare class Set<T> implements Iterable<T> {
  constructor(items?: Iterable<T> | null);
  size: number;
  add(item: T): this;
  has(item: T): boolean;
  delete(item: T): boolean;
  clear(): void;
  forEach(act: (value: T, key: T, set: Set<T>) => void): void;
  keys(): IterableIterator<T>;
  values(): IterableIterator<T>;
  entries(): IterableIterator<[T, T]>;
}
interface ReadonlySet<T> extends Set<T> {}
declare class WeakSet<T> {
  constructor(items?: Iterable<T> | null);
  add(item: T): this;
  has(item: T): boolean;
  delete(item: T): boolean;
}
interface Record<K, V> {
  [key: string]: V;
}

// -- Promises

interface PromiseLike<T> {
  then<R, E = never>(done?: (value: T) => R | PromiseLike<R>, failed?: (reason: any) => E | PromiseLike<E>): Promise<R | E>;
}
declare class Promise<T> {
  constructor(run: (resolve: (value: T | PromiseLike<T>) => void, reject: (reason?: any) => void) => void);
  then<R, E = never>(done?: (value: T) => R | PromiseLike<R>, failed?: (reason: any) => E | PromiseLike<E>): Promise<R | E>;
  catch<E>(failed?: (reason: any) => E | PromiseLike<E>): Promise<T | E>;
  finally(act?: () => void): Promise<T>;
  static resolve<T>(value?: T | PromiseLike<T>): Promise<T>;
  static reject<T = never>(reason?: any): Promise<T>;
  static all<A, B>(items: [A | PromiseLike<A>, B | PromiseLike<B>]): Promise<[Awaited<A>, Awaited<B>]>;
  static all<A, B, C>(items: [A | PromiseLike<A>, B | PromiseLike<B>, C | PromiseLike<C>]): Promise<[Awaited<A>, Awaited<B>, Awaited<C>]>;
  static all<T>(items: Iterable<T | PromiseLike<T>>): Promise<T[]>;
  static race<T>(items: Iterable<T | PromiseLike<T>>): Promise<T>;
  static any<T>(items: Iterable<T | PromiseLike<T>>): Promise<T>;
}
interface Awaited<T> {}

// -- Types that say something about another one

interface Partial<T> {}
interface Required<T> {}
interface Readonly<T> {}
interface Pick<T, K> {}
interface Omit<T, K> {}
interface Exclude<T, U> {}
interface Extract<T, U> {}
interface NoInfer<T> {}
interface NonNullable<T> {}
interface ReturnType<T> {}
interface InstanceType<T> {}
interface Parameters<T> {}
