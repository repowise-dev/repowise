package kotlin.collections

interface Iterator<out T> {
    fun next(): T
    fun hasNext(): Boolean
}

interface MutableIterator<out T> : Iterator<T> {
    fun remove()
}

interface ListIterator<out T> : Iterator<T> {
    fun previous(): T
    fun hasPrevious(): Boolean
    fun nextIndex(): Int
    fun previousIndex(): Int
}

interface Iterable<out T> {
    fun iterator(): Iterator<T>
}

interface Collection<out E> : Iterable<E> {
    val size: Int
    fun isEmpty(): Boolean
    fun contains(element: E): Boolean
    fun containsAll(elements: Collection<E>): Boolean
    fun stream(): Stream<E>
}

interface MutableCollection<E> : Collection<E> {
    fun iterator(): MutableIterator<E>
    fun add(element: E): Boolean
    fun remove(element: E): Boolean
    fun addAll(elements: Collection<E>): Boolean
    fun removeAll(elements: Collection<E>): Boolean
    fun retainAll(elements: Collection<E>): Boolean
    fun removeIf(filter: (E) -> Boolean): Boolean
    fun clear()
}

interface List<out E> : Collection<E> {
    fun get(index: Int): E
    fun indexOf(element: E): Int
    fun lastIndexOf(element: E): Int
    fun listIterator(index: Int = 0): ListIterator<E>
    fun subList(fromIndex: Int, toIndex: Int): List<E>
}

interface MutableList<E> : List<E>, MutableCollection<E> {
    fun add(element: E): Boolean
    fun add(index: Int, element: E)
    fun addAll(elements: Collection<E>): Boolean
    fun addAll(index: Int, elements: Collection<E>): Boolean
    fun set(index: Int, element: E): E
    fun removeAt(index: Int): E
    fun subList(fromIndex: Int, toIndex: Int): MutableList<E>
}

interface Set<out E> : Collection<E>

interface MutableSet<E> : Set<E>, MutableCollection<E>

interface Map<K, out V> {
    val size: Int
    val keys: Set<K>
    val values: Collection<V>
    val entries: Set<Map.Entry<K, V>>
    fun isEmpty(): Boolean
    fun containsKey(key: K): Boolean
    fun containsValue(value: V): Boolean
    fun get(key: K): V?
    fun getOrDefault(key: K, defaultValue: V): V
    fun forEach(action: (K, V) -> Unit)
    interface Entry<out K, out V> {
        val key: K
        val value: V
    }
}

interface MutableMap<K, V> : Map<K, V> {
    val keys: MutableSet<K>
    val values: MutableCollection<V>
    val entries: MutableSet<MutableMap.MutableEntry<K, V>>
    fun put(key: K, value: V): V?
    fun remove(key: K): V?
    fun putAll(from: Map<K, V>)
    fun clear()
    fun putIfAbsent(key: K, value: V): V?
    fun computeIfAbsent(key: K, mappingFunction: (K) -> V): V
    fun computeIfPresent(key: K, remappingFunction: (K, V) -> V?): V?
    fun compute(key: K, remappingFunction: (K, V?) -> V?): V?
    fun merge(key: K, value: V, remappingFunction: (V, V) -> V?): V?
    interface MutableEntry<K, V> : Map.Entry<K, V> {
        fun setValue(newValue: V): V
    }
}

class ArrayList<E>(initial: Any? = null) : MutableList<E>

class LinkedHashSet<E>(initial: Any? = null) : MutableSet<E>

class HashSet<E>(initial: Any? = null) : MutableSet<E>

class LinkedHashMap<K, V>(initial: Any? = null) : MutableMap<K, V>

class HashMap<K, V>(initial: Any? = null) : MutableMap<K, V>

class ArrayDeque<E>(initial: Any? = null) : MutableList<E> {
    fun addFirst(element: E)
    fun addLast(element: E)
    fun removeFirst(): E
    fun removeLast(): E
    fun first(): E
    fun last(): E
}

class IndexedValue<out T>(val index: Int, val value: T) {
    fun component1(): Int
    fun component2(): T
}

interface Grouping<T, out K>

fun <T> listOf(vararg elements: T): List<T>
fun <T> listOfNotNull(vararg elements: T?): List<T>
fun <T> mutableListOf(vararg elements: T): MutableList<T>
fun <T> arrayListOf(vararg elements: T): ArrayList<T>
fun <T> emptyList(): List<T>
fun <T> setOf(vararg elements: T): Set<T>
fun <T> setOfNotNull(vararg elements: T?): Set<T>
fun <T> mutableSetOf(vararg elements: T): MutableSet<T>
fun <T> hashSetOf(vararg elements: T): HashSet<T>
fun <T> linkedSetOf(vararg elements: T): LinkedHashSet<T>
fun <T> emptySet(): Set<T>
fun <K, V> mapOf(vararg pairs: Pair<K, V>): Map<K, V>
fun <K, V> mutableMapOf(vararg pairs: Pair<K, V>): MutableMap<K, V>
fun <K, V> hashMapOf(vararg pairs: Pair<K, V>): HashMap<K, V>
fun <K, V> linkedMapOf(vararg pairs: Pair<K, V>): LinkedHashMap<K, V>
fun <K, V> emptyMap(): Map<K, V>
fun <E> buildList(capacity: Int = 0, builderAction: MutableList<E>.() -> Unit): List<E>
fun <E> buildSet(capacity: Int = 0, builderAction: MutableSet<E>.() -> Unit): Set<E>
fun <K, V> buildMap(capacity: Int = 0, builderAction: MutableMap<K, V>.() -> Unit): Map<K, V>
fun <T> List(size: Int, init: (Int) -> T): List<T>
fun <T> MutableList(size: Int, init: (Int) -> T): MutableList<T>

val <T> Collection<T>.indices: IntRange
val <T> List<T>.lastIndex: Int
fun <T> Collection<T>.isNotEmpty(): Boolean
fun <T> Collection<T>?.isNullOrEmpty(): Boolean
fun <T, C> C.ifEmpty(defaultValue: () -> C): C
fun <T> Collection<T>?.orEmpty(): List<T>
fun <T> List<T>?.orEmpty(): List<T>
fun <T> Set<T>?.orEmpty(): Set<T>
fun <K, V> Map<K, V>?.orEmpty(): Map<K, V>
fun <T> Collection<T>.toTypedArray(): Array<T>
fun <T> Collection<T>.random(): T
fun <T> Collection<T>.containsAll(elements: Collection<T>): Boolean

fun <T> List<T>.getOrNull(index: Int): T?
fun <T> List<T>.getOrElse(index: Int, defaultValue: (Int) -> T): T
fun <T> List<T>.elementAtOrNull(index: Int): T?
fun <T> List<T>.component1(): T
fun <T> List<T>.component2(): T
fun <T> List<T>.component3(): T
fun <T> List<T>.component4(): T
fun <T> List<T>.component5(): T
fun <T> List<T>.slice(indices: Iterable<Int>): List<T>
fun <T> List<T>.dropLast(n: Int): List<T>
fun <T> List<T>.dropLastWhile(predicate: (T) -> Boolean): List<T>
fun <T> List<T>.takeLast(n: Int): List<T>
fun <T> List<T>.takeLastWhile(predicate: (T) -> Boolean): List<T>
fun <T> List<T>.asReversed(): List<T>
fun <T> List<T>.binarySearch(element: T, comparator: Comparator<T>? = null): Int
fun <T, R> List<T>.foldRight(initial: R, operation: (T, R) -> R): R
fun <T> MutableList<T>.sort()
fun <T, R> MutableList<T>.sortBy(selector: (T) -> R)
fun <T, R> MutableList<T>.sortByDescending(selector: (T) -> R)
fun <T> MutableList<T>.sortWith(comparator: Comparator<T>)
fun <T> MutableList<T>.reverse()
fun <T> MutableList<T>.removeFirst(): T
fun <T> MutableList<T>.removeLast(): T
fun <T> MutableList<T>.removeFirstOrNull(): T?
fun <T> MutableList<T>.removeLastOrNull(): T?
fun <T> MutableList<T>.replaceAll(operator: (T) -> T)
fun <T> MutableIterable<T>.removeAll(predicate: (T) -> Boolean): Boolean
fun <T> MutableIterable<T>.retainAll(predicate: (T) -> Boolean): Boolean
fun <T> MutableCollection<T>.addAll(elements: Iterable<T>): Boolean

fun <T, R> Iterable<T>.map(transform: (T) -> R): List<R>
fun <T, R> Iterable<T>.mapNotNull(transform: (T) -> R?): List<R>
fun <T, R> Iterable<T>.mapIndexed(transform: (Int, T) -> R): List<R>
fun <T, R> Iterable<T>.mapIndexedNotNull(transform: (Int, T) -> R?): List<R>
fun <T, R, C> Iterable<T>.mapTo(destination: C, transform: (T) -> R): C
fun <T, R, C> Iterable<T>.mapNotNullTo(destination: C, transform: (T) -> R?): C
fun <T, R> Iterable<T>.flatMap(transform: (T) -> Iterable<R>): List<R>
fun <T, R, C> Iterable<T>.flatMapTo(destination: C, transform: (T) -> Iterable<R>): C
fun <T> Iterable<Iterable<T>>.flatten(): List<T>
fun <T> Iterable<T>.filter(predicate: (T) -> Boolean): List<T>
fun <T> Iterable<T>.filterNot(predicate: (T) -> Boolean): List<T>
fun <T> Iterable<T>.filterIndexed(predicate: (Int, T) -> Boolean): List<T>
fun <T> Iterable<T?>.filterNotNull(): List<T>
fun <R> Iterable<*>.filterIsInstance(): List<R>
fun <T, C> Iterable<T>.filterTo(destination: C, predicate: (T) -> Boolean): C
fun <T, C> Iterable<T>.filterNotTo(destination: C, predicate: (T) -> Boolean): C
fun <T> Iterable<T>.forEach(action: (T) -> Unit)
fun <T> Iterable<T>.forEachIndexed(action: (Int, T) -> Unit)
fun <T, C> C.onEach(action: (T) -> Unit): C
fun <T> Iterable<T>.onEach(action: (T) -> Unit): Iterable<T>
fun <T> Iterable<T>.first(predicate: (T) -> Boolean = {}): T
fun <T> Iterable<T>.firstOrNull(predicate: (T) -> Boolean = {}): T?
fun <T, R> Iterable<T>.firstNotNullOf(transform: (T) -> R?): R
fun <T, R> Iterable<T>.firstNotNullOfOrNull(transform: (T) -> R?): R?
fun <T> Iterable<T>.last(predicate: (T) -> Boolean = {}): T
fun <T> Iterable<T>.lastOrNull(predicate: (T) -> Boolean = {}): T?
fun <T> Iterable<T>.single(predicate: (T) -> Boolean = {}): T
fun <T> Iterable<T>.singleOrNull(predicate: (T) -> Boolean = {}): T?
fun <T> Iterable<T>.find(predicate: (T) -> Boolean): T?
fun <T> Iterable<T>.findLast(predicate: (T) -> Boolean): T?
fun <T> Iterable<T>.elementAt(index: Int): T
fun <T> Iterable<T>.any(predicate: (T) -> Boolean = {}): Boolean
fun <T> Iterable<T>.all(predicate: (T) -> Boolean): Boolean
fun <T> Iterable<T>.none(predicate: (T) -> Boolean = {}): Boolean
fun <T> Iterable<T>.count(predicate: (T) -> Boolean = {}): Int
fun <T> Iterable<T>.contains(element: T): Boolean
fun <T> Iterable<T>.indexOf(element: T): Int
fun <T> Iterable<T>.indexOfFirst(predicate: (T) -> Boolean): Int
fun <T> Iterable<T>.indexOfLast(predicate: (T) -> Boolean): Int
fun <T, K> Iterable<T>.groupBy(keySelector: (T) -> K): Map<K, List<T>>
fun <T, K, V> Iterable<T>.groupBy(keySelector: (T) -> K, valueTransform: (T) -> V): Map<K, List<V>>
fun <T, K> Iterable<T>.groupingBy(keySelector: (T) -> K): Grouping<T, K>
fun <T, K> Grouping<T, K>.eachCount(): Map<K, Int>
fun <T, K, V> Iterable<T>.associate(transform: (T) -> Pair<K, V>): Map<K, V>
fun <T, K> Iterable<T>.associateBy(keySelector: (T) -> K): Map<K, T>
fun <T, K, V> Iterable<T>.associateBy(keySelector: (T) -> K, valueTransform: (T) -> V): Map<K, V>
fun <T, V> Iterable<T>.associateWith(valueSelector: (T) -> V): Map<T, V>
fun <T, R> Iterable<T>.fold(initial: R, operation: (R, T) -> R): R
fun <T, R> Iterable<T>.foldIndexed(initial: R, operation: (Int, R, T) -> R): R
fun <T> Iterable<T>.reduce(operation: (T, T) -> T): T
fun <T> Iterable<T>.reduceOrNull(operation: (T, T) -> T): T?
fun <T, R> Iterable<T>.runningFold(initial: R, operation: (R, T) -> R): List<R>
fun <T> Iterable<T>.sorted(): List<T>
fun <T> Iterable<T>.sortedDescending(): List<T>
fun <T, R> Iterable<T>.sortedBy(selector: (T) -> R?): List<T>
fun <T, R> Iterable<T>.sortedByDescending(selector: (T) -> R?): List<T>
fun <T> Iterable<T>.sortedWith(comparator: Comparator<T>): List<T>
fun <T> Iterable<T>.reversed(): List<T>
fun <T> Iterable<T>.shuffled(random: Any? = null): List<T>
fun <T> Iterable<T>.distinct(): List<T>
fun <T, K> Iterable<T>.distinctBy(selector: (T) -> K): List<T>
fun <T> Iterable<T>.drop(n: Int): List<T>
fun <T> Iterable<T>.dropWhile(predicate: (T) -> Boolean): List<T>
fun <T> Iterable<T>.take(n: Int): List<T>
fun <T> Iterable<T>.takeWhile(predicate: (T) -> Boolean): List<T>
fun <T> Iterable<T>.chunked(size: Int): List<List<T>>
fun <T, R> Iterable<T>.chunked(size: Int, transform: (List<T>) -> R): List<R>
fun <T> Iterable<T>.windowed(size: Int, step: Int = 1, partialWindows: Boolean = false): List<List<T>>
fun <T> Iterable<T>.zipWithNext(): List<Pair<T, T>>
fun <T, R> Iterable<T>.zipWithNext(transform: (T, T) -> R): List<R>
fun <T, R> Iterable<T>.zip(other: Iterable<R>): List<Pair<T, R>>
fun <T, R, V> Iterable<T>.zip(other: Iterable<R>, transform: (T, R) -> V): List<V>
fun <T, R> Iterable<Pair<T, R>>.unzip(): Pair<List<T>, List<R>>
fun <T> Iterable<T>.partition(predicate: (T) -> Boolean): Pair<List<T>, List<T>>
fun <T> Iterable<T>.withIndex(): Iterable<IndexedValue<T>>
fun <T, R> Iterable<T>.maxOf(selector: (T) -> R): R
fun <T, R> Iterable<T>.minOf(selector: (T) -> R): R
fun <T, R> Iterable<T>.maxOfOrNull(selector: (T) -> R): R?
fun <T, R> Iterable<T>.minOfOrNull(selector: (T) -> R): R?
fun <T, R> Iterable<T>.maxBy(selector: (T) -> R): T
fun <T, R> Iterable<T>.minBy(selector: (T) -> R): T
fun <T, R> Iterable<T>.maxByOrNull(selector: (T) -> R): T?
fun <T, R> Iterable<T>.minByOrNull(selector: (T) -> R): T?
fun <T> Iterable<T>.max(): T
fun <T> Iterable<T>.min(): T
fun <T> Iterable<T>.maxOrNull(): T?
fun <T> Iterable<T>.minOrNull(): T?
fun <T> Iterable<T>.maxWithOrNull(comparator: Comparator<T>): T?
fun <T> Iterable<T>.minWithOrNull(comparator: Comparator<T>): T?
fun <T> Iterable<T>.sum(): T
fun <T, R> Iterable<T>.sumOf(selector: (T) -> R): R
fun <T> Iterable<T>.average(): Double
fun <T> Iterable<T>.joinToString(separator: CharSequence = "", prefix: CharSequence = "", postfix: CharSequence = "", limit: Int = -1, truncated: CharSequence = "", transform: (T) -> CharSequence = {}): String
fun <T, A> Iterable<T>.joinTo(buffer: A, separator: CharSequence = "", prefix: CharSequence = "", postfix: CharSequence = "", limit: Int = -1, truncated: CharSequence = "", transform: (T) -> CharSequence = {}): A
fun <T> Iterable<T>.toList(): List<T>
fun <T> Iterable<T>.toMutableList(): MutableList<T>
fun <T> Iterable<T>.toSet(): Set<T>
fun <T> Iterable<T>.toMutableSet(): MutableSet<T>
fun <T> Iterable<T>.toHashSet(): HashSet<T>
fun <T, C> Iterable<T>.toCollection(destination: C): C
fun <T> Iterable<T>.asSequence(): Sequence<T>
fun <T> Iterable<T>.asIterable(): Iterable<T>
operator fun <T> Iterable<T>.plus(element: T): List<T>
operator fun <T> Iterable<T>.plus(elements: Iterable<T>): List<T>
operator fun <T> Iterable<T>.minus(element: T): List<T>
operator fun <T> Iterable<T>.minus(elements: Iterable<T>): List<T>
operator fun <T> Set<T>.plus(element: T): Set<T>
operator fun <T> Set<T>.plus(elements: Iterable<T>): Set<T>
operator fun <T> Set<T>.minus(element: T): Set<T>
operator fun <T> Set<T>.minus(elements: Iterable<T>): Set<T>
infix fun <T> Iterable<T>.union(other: Iterable<T>): Set<T>
infix fun <T> Iterable<T>.intersect(other: Iterable<T>): Set<T>
infix fun <T> Iterable<T>.subtract(other: Iterable<T>): Set<T>
fun <K, V> Iterable<Pair<K, V>>.toMap(): Map<K, V>
fun <T> Iterator<T>.forEach(operation: (T) -> Unit)
fun <T> Iterator<T>.asSequence(): Sequence<T>

fun <K, V> Map<K, V>.isNotEmpty(): Boolean
fun <K, V> Map<K, V>?.isNullOrEmpty(): Boolean
fun <K, V> Map<K, V>.getValue(key: K): V
fun <K, V> Map<K, V>.getOrElse(key: K, defaultValue: () -> V): V
fun <K, V> MutableMap<K, V>.getOrPut(key: K, defaultValue: () -> V): V
fun <K, V> Map<K, V>.contains(key: K): Boolean
fun <K, V, R> Map<K, V>.map(transform: (Map.Entry<K, V>) -> R): List<R>
fun <K, V, R> Map<K, V>.mapNotNull(transform: (Map.Entry<K, V>) -> R?): List<R>
fun <K, V, R> Map<K, V>.mapValues(transform: (Map.Entry<K, V>) -> R): Map<K, R>
fun <K, V, R> Map<K, V>.mapKeys(transform: (Map.Entry<K, V>) -> R): Map<R, V>
fun <K, V, R> Map<K, V>.flatMap(transform: (Map.Entry<K, V>) -> Iterable<R>): List<R>
fun <K, V> Map<K, V>.filter(predicate: (Map.Entry<K, V>) -> Boolean): Map<K, V>
fun <K, V> Map<K, V>.filterNot(predicate: (Map.Entry<K, V>) -> Boolean): Map<K, V>
fun <K, V> Map<K, V>.filterKeys(predicate: (K) -> Boolean): Map<K, V>
fun <K, V> Map<K, V>.filterValues(predicate: (V) -> Boolean): Map<K, V>
fun <K, V> Map<K, V>.forEach(action: (Map.Entry<K, V>) -> Unit)
fun <K, V> Map<K, V>.onEach(action: (Map.Entry<K, V>) -> Unit): Map<K, V>
fun <K, V> Map<K, V>.any(predicate: (Map.Entry<K, V>) -> Boolean = {}): Boolean
fun <K, V> Map<K, V>.all(predicate: (Map.Entry<K, V>) -> Boolean): Boolean
fun <K, V> Map<K, V>.none(predicate: (Map.Entry<K, V>) -> Boolean = {}): Boolean
fun <K, V> Map<K, V>.count(predicate: (Map.Entry<K, V>) -> Boolean = {}): Int
fun <K, V, R> Map<K, V>.maxByOrNull(selector: (Map.Entry<K, V>) -> R): Map.Entry<K, V>?
fun <K, V, R> Map<K, V>.minByOrNull(selector: (Map.Entry<K, V>) -> R): Map.Entry<K, V>?
fun <K, V, R> Map<K, V>.firstNotNullOfOrNull(transform: (Map.Entry<K, V>) -> R?): R?
fun <K, V> Map<K, V>.asSequence(): Sequence<Map.Entry<K, V>>
fun <K, V> Map<K, V>.toList(): List<Pair<K, V>>
fun <K, V> Map<K, V>.toMap(): Map<K, V>
fun <K, V> Map<K, V>.toMutableMap(): MutableMap<K, V>
fun <K, V> Map<K, V>.toSortedMap(): MutableMap<K, V>
operator fun <K, V> Map<K, V>.iterator(): Iterator<Map.Entry<K, V>>
operator fun <K, V> Map<K, V>.plus(pair: Pair<K, V>): Map<K, V>
operator fun <K, V> Map<K, V>.plus(map: Map<K, V>): Map<K, V>
operator fun <K, V> Map<K, V>.minus(key: K): Map<K, V>
operator fun <K, V> Map.Entry<K, V>.component1(): K
operator fun <K, V> Map.Entry<K, V>.component2(): V
fun <K, V> Map.Entry<K, V>.toPair(): Pair<K, V>

val <T> Array<T>.indices: IntRange
val <T> Array<T>.lastIndex: Int
fun <T> Array<T>.asIterable(): Iterable<T>
fun <T> Array<T>.asList(): List<T>
fun <T> Array<T>.isEmpty(): Boolean
fun <T> Array<T>.isNotEmpty(): Boolean
fun <T> Array<T>.copyOf(newSize: Int = 0): Array<T>
fun <T> Array<T>.copyOfRange(fromIndex: Int, toIndex: Int): Array<T>
fun <T> Array<T>.fill(element: T, fromIndex: Int = 0, toIndex: Int = 0)
fun <T> Array<T>.sort()
fun <T> Array<T>.contentEquals(other: Array<T>): Boolean
fun <T> Array<T>.contentHashCode(): Int
fun <T> Array<T>.contentToString(): String
fun <T> Array<T>.getOrNull(index: Int): T?
operator fun <T> Array<T>.plus(element: T): Array<T>
operator fun <T> Array<T>.plus(elements: Array<T>): Array<T>
fun ByteArray.copyOf(newSize: Int = 0): ByteArray
fun ByteArray.copyOfRange(fromIndex: Int, toIndex: Int): ByteArray
fun ByteArray.copyInto(destination: ByteArray, destinationOffset: Int = 0, startIndex: Int = 0, endIndex: Int = 0): ByteArray
fun ByteArray.contentEquals(other: ByteArray?): Boolean
fun ByteArray.contentHashCode(): Int
fun ByteArray.contentToString(): String
fun ByteArray.fill(element: Byte, fromIndex: Int = 0, toIndex: Int = 0)
fun ByteArray.sliceArray(indices: IntRange): ByteArray
fun ByteArray.reversedArray(): ByteArray
fun ByteArray.isEmpty(): Boolean
fun ByteArray.isNotEmpty(): Boolean
operator fun ByteArray.plus(elements: ByteArray): ByteArray
fun IntArray.copyOf(newSize: Int = 0): IntArray
fun IntArray.copyOfRange(fromIndex: Int, toIndex: Int): IntArray
fun Collection<Byte>.toByteArray(): ByteArray
fun Collection<Int>.toIntArray(): IntArray
fun Collection<Long>.toLongArray(): LongArray
fun Collection<Float>.toFloatArray(): FloatArray
fun Collection<Double>.toDoubleArray(): DoubleArray
fun <T> Array<T>.toList(): List<T>
fun <T> Array<T>.toMutableList(): MutableList<T>
fun <T> Array<T>.toSet(): Set<T>
fun <T> Array<T>.withIndex(): Iterable<IndexedValue<T>>
fun <T, R> Array<T>.map(transform: (T) -> R): List<R>
fun <T, R> Array<T>.mapIndexed(transform: (Int, T) -> R): List<R>
fun <T, R> Array<T>.mapNotNull(transform: (T) -> R?): List<R>
fun <T> Array<T>.filter(predicate: (T) -> Boolean): List<T>
fun <T> Array<T>.forEach(action: (T) -> Unit)
fun <T> Array<T>.forEachIndexed(action: (Int, T) -> Unit)
fun <T> Array<T>.any(predicate: (T) -> Boolean): Boolean
fun <T> Array<T>.all(predicate: (T) -> Boolean): Boolean
fun <T> Array<T>.none(predicate: (T) -> Boolean): Boolean
fun <T> Array<T>.count(predicate: (T) -> Boolean): Int
fun <T> Array<T>.contains(element: T): Boolean
fun <T> Array<T>.indexOf(element: T): Int
fun <T> Array<T>.first(): T
fun <T> Array<T>.first(predicate: (T) -> Boolean): T
fun <T> Array<T>.firstOrNull(): T?
fun <T> Array<T>.firstOrNull(predicate: (T) -> Boolean): T?
fun <T> Array<T>.find(predicate: (T) -> Boolean): T?
fun <T> Array<T>.last(): T
fun <T> Array<T>.lastOrNull(): T?
fun <T> Array<T>.single(): T
fun <T> Array<T>.single(predicate: (T) -> Boolean): T
fun <T> Array<T>.joinToString(separator: CharSequence = "", prefix: CharSequence = "", postfix: CharSequence = "", limit: Int = 0, truncated: CharSequence = "", transform: ((T) -> CharSequence)? = null): String
fun <T, K> Array<T>.associateBy(keySelector: (T) -> K): Map<K, T>
fun <T, K, V> Array<T>.associate(transform: (T) -> Pair<K, V>): Map<K, V>
fun <T, K> Array<T>.groupBy(keySelector: (T) -> K): Map<K, List<T>>
fun <T, R> Array<T>.flatMap(transform: (T) -> Iterable<R>): List<R>
fun <T, R> Array<T>.fold(initial: R, operation: (R, T) -> R): R
fun <K, V> Array<Pair<K, V>>.toMap(): Map<K, V>
fun <K, V> Pair<K, V>.toMap(): Map<K, V>
fun <T, K, M> Iterable<T>.associateByTo(destination: M, keySelector: (T) -> K): M
fun <T, M> Iterable<T>.associateTo(destination: M, transform: (T) -> Any?): M
operator fun <K, V> MutableMap<K, V>.set(key: K, value: V)
fun <T> MutableList<T>.sortDescending()
