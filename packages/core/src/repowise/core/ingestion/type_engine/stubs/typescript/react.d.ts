// The hooks and wrappers of React that hand back what they are given.

export interface RefObject<T> {
  current: T;
}
export interface MutableRefObject<T> {
  current: T;
}
export interface Context<T> {
  Provider: any;
  Consumer: any;
}
export interface FunctionComponent<P> {
  (props: P): any;
}
export type FC<P> = FunctionComponent<P>;
export type PropsWithChildren<P> = P;
export type Dispatch<A> = (value: A) => void;

export function useState<S>(first: S | (() => S)): [S, (value: S | ((previous: S) => S)) => void];
export function useReducer<S, A>(reduce: (state: S, action: A) => S, first: S): [S, (action: A) => void];
export function useRef<T>(first?: T | null): RefObject<T>;
export function useMemo<T>(make: () => T, deps?: any[]): T;
export function useCallback<T>(callback: T, deps?: any[]): T;
export function useContext<T>(context: Context<T>): T;
export function use<T>(from: Context<T> | Promise<T>): T;
export function useDeferredValue<T>(value: T): T;
export function useEffectEvent<T>(callback: T): T;
export function createContext<T>(first: T): Context<T>;
export function cache<T>(f: T): T;
