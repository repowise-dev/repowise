<?php
// The global helpers of Laravel, for a repo whose composer.json names it.

namespace {
    /**
     * @template T
     * @param class-string<T>|string $abstract
     * @return ($abstract is class-string<T> ? T : \Illuminate\Foundation\Application)
     */
    function app($abstract = null, array $parameters = []) {}
    /**
     * @template T
     * @param class-string<T>|string $name
     * @return T
     */
    function resolve($name, array $parameters = []) {}
    /**
     * @template T
     * @param iterable<T> $value
     * @return \Illuminate\Support\Collection<int, T>
     */
    function collect($value = []) {}
    /**
     * @template T
     * @param T $value
     * @param (callable(T): mixed)|null $callback
     * @return T
     */
    function tap($value, $callback = null) {}
    /**
     * @template T
     * @template R
     * @param T $value
     * @param (callable(T): R)|null $callback
     * @return ($callback is null ? T : R)
     */
    function with($value, $callback = null) {}
    /**
     * @template T
     * @param callable(): T $callback
     * @return T
     */
    function once($callback) {}
}
