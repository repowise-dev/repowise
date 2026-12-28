<?php
// Signatures of Laravel that hand on the application's own types: the container,
// models, their queries and relations, and collections. Relations name the related
// model first, so the further type arguments that newer versions take are not needed.

namespace Psr\Container {
    interface ContainerInterface {
        /**
         * @template T
         * @param class-string<T>|string $id
         * @return T
         */
        public function get(string $id);
    }
}

namespace Illuminate\Contracts\Container {
    interface Container extends \Psr\Container\ContainerInterface {
        /**
         * @template T
         * @param class-string<T>|string $abstract
         * @return T
         */
        public function make($abstract, array $parameters = []);
        /**
         * @template T
         * @param class-string<T>|string $abstract
         * @return T
         */
        public function makeWith($abstract, array $parameters = []);
        /**
         * @template T
         * @param class-string<T>|string $abstract
         * @return T
         */
        public function build($abstract);
        /**
         * @template T
         * @template S
         * @param class-string<T>|string $abstract
         * @param S $instance
         * @return S
         */
        public function instance($abstract, $instance);
    }
}

namespace Illuminate\Container {
    class Container implements \Illuminate\Contracts\Container\Container {
        /** @return static */
        public static function getInstance() {}
    }
}

namespace Illuminate\Contracts\Foundation {
    interface Application extends \Illuminate\Contracts\Container\Container {}
}

namespace Illuminate\Foundation {
    class Application extends \Illuminate\Container\Container implements \Illuminate\Contracts\Foundation\Application {}
}

namespace Illuminate\Support\Facades {
    // Hands every call on to what the container holds under its name.
    abstract class Facade {
        public static function getFacadeRoot() {}
        public static function clearResolvedInstance($name = null) {}
        public static function shouldReceive() {}
        public static function expects() {}
        public static function partialMock() {}
        public static function spy() {}
        public static function swap($instance) {}
        public static function __callStatic($method, $args) {}
    }
}

namespace Illuminate\Support {
    /**
     * @property \Illuminate\Contracts\Foundation\Application $app
     */
    abstract class ServiceProvider {}

    /**
     * @template TKey
     * @template TValue
     */
    interface Enumerable extends \IteratorAggregate {}

    /**
     * @template TKey
     * @template TValue
     * @implements \IteratorAggregate<TKey, TValue>
     * @implements \ArrayAccess<TKey, TValue>
     */
    class Collection implements \ArrayAccess, \IteratorAggregate {
        public function __call($method, $parameters) {}
        public static function __callStatic($method, $parameters) {}
        /** @param iterable<TValue> $items */
        public function __construct($items = []) {}
        /** @return TValue[] */
        public function all() {}
        /** @return TValue|null */
        public function first($callback = null, $default = null) {}
        /** @return TValue */
        public function firstOrFail($key = null, $operator = null, $value = null) {}
        /** @return TValue|null */
        public function firstWhere($key, $operator = null, $value = null) {}
        /** @return TValue|null */
        public function last($callback = null, $default = null) {}
        /** @return TValue|null */
        public function get($key, $default = null) {}
        /** @return ($count is null ? TValue|null : static) */
        public function pop($count = null) {}
        /** @return ($count is null ? TValue|null : static) */
        public function shift($count = null) {}
        /** @return TValue|null */
        public function pull($key, $default = null) {}
        /** @return ($number is null ? TValue : static) */
        public function random($number = null) {}
        /** @return TValue */
        public function sole($key = null, $operator = null, $value = null) {}
        /**
         * @param callable(TValue, mixed): mixed $callback
         * @return static
         */
        public function each($callback) {}
        /**
         * @param (callable(TValue, mixed): bool)|null $callback
         * @return static
         */
        public function filter($callback = null) {}
        /**
         * @param callable(TValue, mixed): bool $callback
         * @return static
         */
        public function reject($callback = true) {}
        /**
         * @template T
         * @param callable(TValue, mixed): T $callback
         * @return Collection<TKey, T>
         */
        public function map($callback) {}
        /**
         * @template T
         * @param callable(TValue, mixed): iterable<T> $callback
         * @return Collection<TKey, T>
         */
        public function flatMap($callback) {}
        /**
         * @template T
         * @param class-string<T> $class
         * @return Collection<TKey, T>
         */
        public function mapInto($class) {}
        /**
         * @param callable(TValue, mixed): mixed $callback
         * @return Collection<TKey, mixed>
         */
        public function mapWithKeys($callback) {}
        /**
         * @template T
         * @param callable(T, TValue, mixed): T $callback
         * @param T $initial
         * @return T
         */
        public function reduce($callback, $initial = null) {}
        /**
         * @param callable(TValue, mixed): mixed $key
         */
        public function contains($key, $operator = null, $value = null): bool {}
        /**
         * @param callable(TValue, mixed): mixed $key
         */
        public function some($key, $operator = null, $value = null): bool {}
        /**
         * @param callable(TValue, mixed): mixed $key
         */
        public function every($key, $operator = null, $value = null): bool {}
        /** @param callable(TValue, mixed): mixed $callback */
        public function sum($callback = null) {}
        /** @param callable(TValue, mixed): mixed $callback */
        public function max($callback = null) {}
        /** @param callable(TValue, mixed): mixed $callback */
        public function min($callback = null) {}
        /**
         * @param callable(TValue, mixed): mixed $callback
         * @return static
         */
        public function sortBy($callback, $options = 0, $descending = false) {}
        /**
         * @param callable(TValue, mixed): mixed $callback
         * @return static
         */
        public function sortByDesc($callback, $options = 0) {}
        /**
         * @param callable(TValue, TValue): int $callback
         * @return static
         */
        public function sort($callback = null) {}
        /**
         * @param callable(TValue, mixed): mixed $key
         * @return static
         */
        public function unique($key = null, $strict = false) {}
        /**
         * @param callable(TValue, mixed): mixed $groupBy
         * @return Collection<TKey, Collection<TKey, TValue>>
         */
        public function groupBy($groupBy, $preserveKeys = false) {}
        /**
         * @param callable(TValue, mixed): mixed $keyBy
         * @return static
         */
        public function keyBy($keyBy) {}
        /** @return Collection<TKey, static> */
        public function chunk($size) {}
        /** @return static */
        public function values() {}
        /** @return static */
        public function where($key, $operator = null, $value = null) {}
        /** @return static */
        public function whereIn($key, $values, $strict = false) {}
        /** @return static */
        public function whereNotIn($key, $values, $strict = false) {}
        /** @return static */
        public function whereNotNull($key = null) {}
        /** @return static */
        public function whereNull($key = null) {}
        /**
         * @template T
         * @param class-string<T> $type
         * @return Collection<TKey, T>
         */
        public function whereInstanceOf($type) {}
        /** @return static */
        public function take($limit) {}
        /** @return static */
        public function skip($count) {}
        /** @return static */
        public function slice($offset, $length = null) {}
        /** @return static */
        public function splice($offset, $length = null, $replacement = []) {}
        /** @return static */
        public function reverse() {}
        /** @return static */
        public function shuffle() {}
        /** @return static */
        public function merge($items) {}
        /** @return static */
        public function concat($source) {}
        /** @return static */
        public function push(...$values) {}
        /** @return static */
        public function put($key, $value) {}
        /** @return static */
        public function add($item) {}
        /** @return static */
        public function prepend($value, $key = null) {}
        /** @return static */
        public function diff($items) {}
        /** @return static */
        public function intersect($items) {}
        /** @return static */
        public function only($keys) {}
        /** @return static */
        public function except($keys) {}
        /** @return static */
        public function forget($keys) {}
        /** @return static */
        public function sortKeys($options = 0, $descending = false) {}
        /** @return static */
        public function collect() {}
        /** @return static */
        public function toBase() {}
        /** @return static */
        public function tap($callback) {}
        /**
         * @template R
         * @param (callable(static, mixed): R)|null $callback
         * @return static|R
         */
        public function when($value = null, $callback = null, $default = null) {}
        /**
         * @template R
         * @param (callable(static, mixed): R)|null $callback
         * @return static|R
         */
        public function unless($value = null, $callback = null, $default = null) {}
    }

    /**
     * @template TKey
     * @template TValue
     * @extends Collection<TKey, TValue>
     */
    class LazyCollection extends Collection {}
}

namespace Illuminate\Database\Eloquent {
    /**
     * @template TKey
     * @template TModel
     * @extends \Illuminate\Support\Collection<TKey, TModel>
     */
    class Collection extends \Illuminate\Support\Collection {
        /** @return TModel|null */
        public function find($key, $default = null) {}
        /** @return static */
        public function load($relations) {}
        /** @return static */
        public function loadMissing($relations) {}
        /** @return static */
        public function fresh($with = []) {}
    }

    /**
     * @template TModel
     */
    class Builder {
        public function __call($method, $parameters) {}
        public static function __callStatic($method, $parameters) {}
        /** @return TModel|null */
        public function first($columns = ['*']) {}
        /** @return TModel */
        public function firstOrFail($columns = ['*']) {}
        /** @return TModel */
        public function firstOrNew($attributes = [], $values = []) {}
        /** @return TModel */
        public function firstOrCreate($attributes = [], $values = []) {}
        /** @return TModel */
        public function updateOrCreate($attributes, $values = []) {}
        /** @return TModel|null */
        public function firstWhere($column, $operator = null, $value = null, $boolean = 'and') {}
        /** @return TModel */
        public function sole($columns = ['*']) {}
        /** @return TModel|null */
        public function find($id, $columns = ['*']) {}
        /** @return TModel */
        public function findOrFail($id, $columns = ['*']) {}
        /** @return TModel */
        public function findOrNew($id, $columns = ['*']) {}
        /** @return Collection<int, TModel> */
        public function findMany($ids, $columns = ['*']) {}
        /** @return TModel */
        public function create($attributes = []) {}
        /** @return TModel */
        public function forceCreate($attributes) {}
        /** @return TModel */
        public function make($attributes = []) {}
        /** @return TModel */
        public function newModelInstance($attributes = []) {}
        /** @return TModel */
        public function getModel() {}
        /** @return Collection<int, TModel> */
        public function get($columns = ['*']) {}
        /** @return \Illuminate\Support\LazyCollection<int, TModel> */
        public function cursor() {}
        /** @return \Illuminate\Support\LazyCollection<int, TModel> */
        public function lazy($size = 1000) {}
        /** @return \Illuminate\Support\LazyCollection<int, TModel> */
        public function lazyById($size = 1000, $column = null, $alias = null) {}
        /** @param callable(Collection<int, TModel>, int): mixed $callback */
        public function chunk($count, $callback) {}
        /** @param callable(Collection<int, TModel>, int): mixed $callback */
        public function chunkById($count, $callback, $column = null, $alias = null) {}
        /** @param callable(TModel, int): mixed $callback */
        public function each($callback, $count = 1000) {}
        /** @return \Illuminate\Contracts\Pagination\LengthAwarePaginator<int, TModel> */
        public function paginate($perPage = null, $columns = ['*'], $pageName = 'page', $page = null) {}
        /** @return \Illuminate\Contracts\Pagination\LengthAwarePaginator<int, TModel> */
        public function simplePaginate($perPage = null, $columns = ['*'], $pageName = 'page', $page = null) {}
        /** @return static */
        public function where($column, $operator = null, $value = null, $boolean = 'and') {}
        /** @return static */
        public function orWhere($column, $operator = null, $value = null) {}
        /** @return static */
        public function whereIn($column, $values, $boolean = 'and', $not = false) {}
        /** @return static */
        public function whereNotIn($column, $values, $boolean = 'and') {}
        /** @return static */
        public function whereNull($columns, $boolean = 'and', $not = false) {}
        /** @return static */
        public function whereNotNull($columns, $boolean = 'and') {}
        /** @return static */
        public function whereKey($id) {}
        /** @return static */
        public function whereKeyNot($id) {}
        /** @return static */
        public function whereHas($relation, $callback = null, $operator = '>=', $count = 1) {}
        /** @return static */
        public function orWhereHas($relation, $callback = null, $operator = '>=', $count = 1) {}
        /** @return static */
        public function whereDoesntHave($relation, $callback = null) {}
        /** @return static */
        public function has($relation, $operator = '>=', $count = 1, $boolean = 'and', $callback = null) {}
        /** @return static */
        public function whereDate($column, $operator, $value = null, $boolean = 'and') {}
        /** @return static */
        public function whereRaw($sql, $bindings = [], $boolean = 'and') {}
        /** @return static */
        public function whereBetween($column, $values, $boolean = 'and', $not = false) {}
        /** @return static */
        public function whereExists($callback, $boolean = 'and', $not = false) {}
        /** @return static */
        public function whereColumn($first, $operator = null, $second = null, $boolean = 'and') {}
        /** @return static */
        public function with($relations, $callback = null) {}
        /** @return static */
        public function without($relations) {}
        /** @return static */
        public function withCount($relations) {}
        /** @return static */
        public function withTrashed($withTrashed = true) {}
        /** @return static */
        public function onlyTrashed() {}
        /** @return static */
        public function withoutTrashed() {}
        /** @return static */
        public function withoutGlobalScope($scope) {}
        /** @return static */
        public function withoutGlobalScopes($scopes = null) {}
        /** @return static */
        public function select($columns = ['*']) {}
        /** @return static */
        public function addSelect($column) {}
        /** @return static */
        public function selectRaw($expression, $bindings = []) {}
        /** @return static */
        public function distinct() {}
        /** @return static */
        public function from($table, $as = null) {}
        /** @return static */
        public function join($table, $first, $operator = null, $second = null, $type = 'inner', $where = false) {}
        /** @return static */
        public function leftJoin($table, $first, $operator = null, $second = null) {}
        /** @return static */
        public function groupBy(...$groups) {}
        /** @return static */
        public function having($column, $operator = null, $value = null, $boolean = 'and') {}
        /** @return static */
        public function orderBy($column, $direction = 'asc') {}
        /** @return static */
        public function orderByDesc($column) {}
        /** @return static */
        public function orderByRaw($sql, $bindings = []) {}
        /** @return static */
        public function latest($column = null) {}
        /** @return static */
        public function oldest($column = null) {}
        /** @return static */
        public function inRandomOrder($seed = '') {}
        /** @return static */
        public function reorder($column = null, $direction = 'asc') {}
        /** @return static */
        public function limit($value) {}
        /** @return static */
        public function take($value) {}
        /** @return static */
        public function skip($value) {}
        /** @return static */
        public function offset($value) {}
        /** @return static */
        public function lockForUpdate() {}
        /**
         * @template R
         * @param (callable(static, mixed): R)|null $callback
         * @return static|R
         */
        public function when($value = null, $callback = null, $default = null) {}
        /**
         * @template R
         * @param (callable(static, mixed): R)|null $callback
         * @return static|R
         */
        public function unless($value = null, $callback = null, $default = null) {}
        /** @return static */
        public function tap($callback) {}
        /** @return static */
        public function clone() {}
        /** @return static */
        public function newQuery() {}
    }

    /**
     * What a model has not itself it asks a new query of.
     * @mixin Builder<static>
     */
    abstract class Model {
        /** @return Builder<static> */
        public static function query() {}
        /** @return Builder<static> */
        public static function with($relations) {}
        /** @return Collection<int, static> */
        public static function all($columns = ['*']) {}
        /** @return Builder<static> */
        public function newQuery() {}
        /** @return Builder<static> */
        public function newModelQuery() {}
        /** @return static */
        public function newInstance($attributes = [], $exists = false) {}
        /** @return static */
        public function fill($attributes) {}
        /** @return static */
        public function forceFill($attributes) {}
        /** @return static */
        public function load($relations) {}
        /** @return static */
        public function loadMissing($relations) {}
        /** @return static */
        public function loadCount($relations) {}
        /** @return static */
        public function refresh() {}
        /** @return static|null */
        public function fresh($with = []) {}
        /** @return static */
        public function replicate($except = null) {}
        /** @return static */
        public function setAttribute($key, $value) {}
        /** @return static */
        public function setRelation($relation, $value) {}
        /** @return static */
        public function makeHidden($attributes) {}
        /** @return static */
        public function makeVisible($attributes) {}
        /**
         * @template T
         * @param class-string<T> $related
         * @return Relations\HasOne<T>
         */
        public function hasOne($related, $foreignKey = null, $localKey = null) {}
        /**
         * @template T
         * @param class-string<T> $related
         * @return Relations\HasMany<T>
         */
        public function hasMany($related, $foreignKey = null, $localKey = null) {}
        /**
         * @template T
         * @param class-string<T> $related
         * @return Relations\BelongsTo<T>
         */
        public function belongsTo($related, $foreignKey = null, $ownerKey = null, $relation = null) {}
        /**
         * @template T
         * @param class-string<T> $related
         * @return Relations\BelongsToMany<T>
         */
        public function belongsToMany($related, $table = null, $foreignPivotKey = null, $relatedPivotKey = null) {}
        /**
         * @template T
         * @param class-string<T> $related
         * @return Relations\MorphOne<T>
         */
        public function morphOne($related, $name, $type = null, $id = null, $localKey = null) {}
        /**
         * @template T
         * @param class-string<T> $related
         * @return Relations\MorphMany<T>
         */
        public function morphMany($related, $name, $type = null, $id = null, $localKey = null) {}
        /**
         * @template T
         * @param class-string<T> $related
         * @return Relations\MorphToMany<T>
         */
        public function morphToMany($related, $name, $table = null) {}
        /**
         * @template T
         * @param class-string<T> $related
         * @return Relations\HasManyThrough<T>
         */
        public function hasManyThrough($related, $through, $firstKey = null, $secondKey = null) {}
        /**
         * @template T
         * @param class-string<T> $related
         * @return Relations\HasOneThrough<T>
         */
        public function hasOneThrough($related, $through, $firstKey = null, $secondKey = null) {}
    }
}

namespace Illuminate\Database\Eloquent\Relations {
    /**
     * @template TRelated
     * @extends \Illuminate\Database\Eloquent\Builder<TRelated>
     */
    abstract class Relation extends \Illuminate\Database\Eloquent\Builder {
        /** @return TRelated */
        public function getRelated() {}
        /** @return \Illuminate\Database\Eloquent\Builder<TRelated> */
        public function getQuery() {}
        /** @return TRelated */
        public function save($model) {}
    }
    /**
     * @template TRelated
     * @extends Relation<TRelated>
     */
    class HasOne extends Relation {}
    /**
     * @template TRelated
     * @extends Relation<TRelated>
     */
    class HasMany extends Relation {}
    /**
     * @template TRelated
     * @extends Relation<TRelated>
     */
    class BelongsTo extends Relation {}
    /**
     * @template TRelated
     * @extends Relation<TRelated>
     */
    class BelongsToMany extends Relation {}
    /**
     * @template TRelated
     * @extends Relation<TRelated>
     */
    class MorphOne extends Relation {}
    /**
     * @template TRelated
     * @extends Relation<TRelated>
     */
    class MorphMany extends Relation {}
    /**
     * @template TRelated
     * @extends BelongsToMany<TRelated>
     */
    class MorphToMany extends BelongsToMany {}
    /**
     * @template TRelated
     * @extends BelongsTo<TRelated>
     */
    class MorphTo extends BelongsTo {}
    /**
     * @template TRelated
     * @extends Relation<TRelated>
     */
    class HasManyThrough extends Relation {}
    /**
     * @template TRelated
     * @extends Relation<TRelated>
     */
    class HasOneThrough extends Relation {}
}

namespace Illuminate\Database\Eloquent\Factories {
    /**
     * @template TModel
     */
    abstract class Factory {
        /** @return static */
        public static function new($attributes = []) {}
        /** @return static */
        public static function times(int $count) {}
        /** @return static */
        public function count(?int $count) {}
        /** @return static */
        public function state($state) {}
        /** @return static */
        public function sequence(...$sequence) {}
        /** @return static */
        public function has($factory, $relationship = null) {}
        /** @return static */
        public function for($factory, $relationship = null) {}
        /** @return static */
        public function hasAttached($factory, $pivot = [], $relationship = null) {}
        /** @return static */
        public function recycle($model) {}
        /** @return static */
        public function afterMaking($callback) {}
        /** @return static */
        public function afterCreating($callback) {}
        /** @return static */
        public function trashed() {}
        /** @return static */
        public function connection(?string $connection = null) {}
        /** @return \Illuminate\Database\Eloquent\Collection<int, TModel>|TModel */
        public function create($attributes = [], $parent = null) {}
        /** @return \Illuminate\Database\Eloquent\Collection<int, TModel>|TModel */
        public function createQuietly($attributes = [], $parent = null) {}
        /** @return TModel */
        public function createOne($attributes = []) {}
        /** @return \Illuminate\Database\Eloquent\Collection<int, TModel> */
        public function createMany($records = null) {}
        /** @return \Illuminate\Database\Eloquent\Collection<int, TModel>|TModel */
        public function make($attributes = [], $parent = null) {}
        /** @return TModel */
        public function makeOne($attributes = []) {}
    }
}

namespace Illuminate\Foundation\Testing {
    abstract class TestCase extends \PHPUnit\Framework\TestCase {
        /** @var \Illuminate\Foundation\Application */
        protected $app;
        /**
         * @template T
         * @param class-string<T> $abstract
         * @return \Mockery\MockInterface&T
         */
        protected function mock($abstract, $mock = null) {}
        /**
         * @template T
         * @param class-string<T> $abstract
         * @return \Mockery\MockInterface&T
         */
        protected function partialMock($abstract, $mock = null) {}
        /**
         * @template T
         * @param class-string<T> $abstract
         * @return \Mockery\MockInterface&T
         */
        protected function spy($abstract, $mock = null) {}
    }
}

namespace Illuminate\Contracts\Pagination {
    /**
     * @template TKey
     * @template TValue
     * @extends \Traversable<TKey, TValue>
     */
    interface Paginator extends \Traversable {
        /** @return TValue[] */
        public function items();
        public function __call($method, $parameters);
    }
    /**
     * @template TKey
     * @template TValue
     * @extends Paginator<TKey, TValue>
     */
    interface LengthAwarePaginator extends Paginator {
        /** @return \Illuminate\Support\Collection<TKey, TValue> */
        public function getCollection();
    }
}
