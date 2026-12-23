<?php
// Signatures of what PHP itself brings, for what they hand on: elements, callbacks,
// objects. Only what the engine needs to follow a value is here.

/**
 * @template-covariant TKey
 * @template-covariant TValue
 */
interface Traversable {}

/**
 * @template TKey
 * @template TValue
 * @extends Traversable<TKey, TValue>
 */
interface Iterator extends Traversable {
    /** @return TValue */
    public function current();
    public function next(): void;
    /** @return TKey */
    public function key();
    public function valid(): bool;
    public function rewind(): void;
}

/**
 * @template TKey
 * @template TValue
 * @extends Traversable<TKey, TValue>
 */
interface IteratorAggregate extends Traversable {
    /** @return Traversable<TKey, TValue> */
    public function getIterator();
}

/**
 * @template TKey
 * @template TValue
 * @template TSend
 * @template TReturn
 * @implements Iterator<TKey, TValue>
 */
class Generator implements Iterator {
    /** @return TValue */
    public function current() {}
    /** @return TReturn */
    public function getReturn() {}
    /** @return TValue */
    public function send($value) {}
}

/**
 * @template TKey
 * @template TValue
 */
interface ArrayAccess {
    public function offsetExists($offset): bool;
    /** @return TValue */
    public function offsetGet($offset);
    public function offsetSet($offset, $value): void;
    public function offsetUnset($offset): void;
}

/**
 * @template TKey
 * @template TValue
 * @implements Iterator<TKey, TValue>
 * @implements ArrayAccess<TKey, TValue>
 */
class ArrayIterator implements Iterator, ArrayAccess {
    /** @param array<TKey, TValue> $array */
    public function __construct($array = []) {}
}

/**
 * @template TKey
 * @template TValue
 * @implements IteratorAggregate<TKey, TValue>
 * @implements ArrayAccess<TKey, TValue>
 */
class ArrayObject implements IteratorAggregate, ArrayAccess {
    /** @param array<TKey, TValue> $array */
    public function __construct($array = []) {}
}

/**
 * @template TValue
 * @implements Iterator<int, TValue>
 * @implements ArrayAccess<int, TValue>
 */
class SplDoublyLinkedList implements Iterator, ArrayAccess {
    /** @return TValue */
    public function pop() {}
    /** @return TValue */
    public function shift() {}
    /** @return TValue */
    public function top() {}
    /** @return TValue */
    public function bottom() {}
}

/**
 * @template TValue
 * @extends SplDoublyLinkedList<TValue>
 */
class SplQueue extends SplDoublyLinkedList {
    /** @return TValue */
    public function dequeue() {}
}

/**
 * @template TValue
 * @extends SplDoublyLinkedList<TValue>
 */
class SplStack extends SplDoublyLinkedList {}

/**
 * @template TValue
 * @implements IteratorAggregate<int, TValue>
 * @implements ArrayAccess<int, TValue>
 */
class SplFixedArray implements IteratorAggregate, ArrayAccess {
    /** @return TValue[] */
    public function toArray() {}
}

/**
 * @template TObject
 * @template TData
 * @implements Iterator<int, TObject>
 * @implements ArrayAccess<TObject, TData>
 */
class SplObjectStorage implements Iterator, ArrayAccess {}

/**
 * @template TKey
 * @template TValue
 * @implements IteratorAggregate<TKey, TValue>
 * @implements ArrayAccess<TKey, TValue>
 */
class WeakMap implements IteratorAggregate, ArrayAccess {}

/**
 * @template T
 */
class WeakReference {
    /** @return T|null */
    public function get() {}
    /**
     * @template O
     * @param O $object
     * @return WeakReference<O>
     */
    public static function create($object) {}
}

/**
 * @template T
 */
class ReflectionClass {
    /** @param T|class-string<T> $class */
    public function __construct($class) {}
    /** @return T */
    public function newInstance(...$args) {}
    /** @return T */
    public function newInstanceArgs($args = []) {}
    /** @return T */
    public function newInstanceWithoutConstructor() {}
}

interface UnitEnum {
    /** @return static[] */
    public static function cases(): array;
}
interface BackedEnum extends UnitEnum {
    public static function from($value): static;
    public static function tryFrom($value): ?static;
}

/**
 * @template T
 * @template U
 * @param (callable(T, mixed, mixed): U)|null $callback
 * @param T[] $array
 * @return U[]
 */
function array_map($callback, $array, ...$arrays) {}

/**
 * @template T
 * @param T[] $array
 * @param (callable(T, mixed): mixed)|null $callback
 * @return T[]
 */
function array_filter($array, $callback = null, $mode = 0) {}

/**
 * @template T
 * @template C
 * @param T[] $array
 * @param callable(C, T): C $callback
 * @param C $initial
 * @return C
 */
function array_reduce($array, $callback, $initial = null) {}

/**
 * @template T
 * @param T[] $array
 * @param callable(T, T): int $callback
 */
function usort(&$array, $callback) {}

/**
 * @template T
 * @param T[] $array
 * @param callable(T, T): int $callback
 */
function uasort(&$array, $callback) {}

/**
 * @template T
 * @param T[] $array
 * @param callable(T, mixed): mixed $callback
 */
function array_walk(&$array, $callback, $arg = null) {}

/**
 * @template T
 * @param T[] $array
 * @param callable(T, mixed): bool $callback
 * @return T|null
 */
function array_find($array, $callback) {}

/**
 * @template T
 * @param T[] $array
 * @param callable(T, mixed): bool $callback
 */
function array_any($array, $callback): bool {}

/**
 * @template T
 * @param T[] $array
 * @param callable(T, mixed): bool $callback
 */
function array_all($array, $callback): bool {}


/**
 * @template T
 * @param T[] $array
 * @return T
 */
function current($array) {}

/**
 * @template T
 * @param T[] $array
 * @return T
 */
function reset(&$array) {}

/**
 * @template T
 * @param T[] $array
 * @return T
 */
function end(&$array) {}

/**
 * @template T
 * @param T[] $array
 * @return T
 */
function next(&$array) {}

/**
 * @template T
 * @param T[] $array
 * @return T
 */
function prev(&$array) {}

/**
 * @template T
 * @param T[] $array
 * @return T
 */
function array_pop(&$array) {}

/**
 * @template T
 * @param T[] $array
 * @return T
 */
function array_shift(&$array) {}

/**
 * @template T
 * @param T[] $array
 * @return T
 */
function array_first($array) {}

/**
 * @template T
 * @param T[] $array
 * @return T
 */
function array_last($array) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_values($array) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_reverse($array, $preserve = false) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_slice($array, $offset, $length = null, $preserve = false) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_splice(&$array, $offset, $length = null, $replacement = []) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_unique($array, $flags = 0) {}

/**
 * @template T
 * @param T[] $array
 * @return T[][]
 */
function array_chunk($array, $length, $preserve = false) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_pad($array, $length, $value) {}

/**
 * @template T
 * @param T[] ...$arrays
 * @return T[]
 */
function array_merge(...$arrays) {}

/**
 * @template T
 * @param T[] ...$arrays
 * @return T[]
 */
function array_replace(...$arrays) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_diff($array, ...$arrays) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_diff_key($array, ...$arrays) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_udiff($array, ...$arrays) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_intersect($array, ...$arrays) {}

/**
 * @template T
 * @param T[] $array
 * @return T[]
 */
function array_intersect_key($array, ...$arrays) {}

/**
 * @template T
 * @param mixed $keys
 * @param T[] $values
 * @return T[]
 */
function array_combine($keys, $values) {}

/**
 * @template T
 * @param mixed $keys
 * @param T $value
 * @return T[]
 */
function array_fill_keys($keys, $value) {}

/**
 * @template T
 * @param mixed $start
 * @param mixed $count
 * @param T $value
 * @return T[]
 */
function array_fill($start, $count, $value) {}

/**
 * @template T
 * @param iterable<T> $iterator
 * @return T[]
 */
function iterator_to_array($iterator, $preserve = true) {}

/**
 * @template T
 * @param T $object
 * @return class-string<T>
 */
function get_class($object) {}
/** @return string[] */
function array_keys($array, $value = null) {}
/** @return string[] */
function explode($separator, $string, $limit = 0) {}

/**
 * @template T
 * @param callable(): T $callback
 * @return T
 */
function call_user_func($callback, ...$args) {}
