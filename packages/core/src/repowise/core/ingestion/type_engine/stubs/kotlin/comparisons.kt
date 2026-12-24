package kotlin.comparisons

fun interface Comparator<T> {
    fun compare(a: T, b: T): Int
}

fun <T> compareBy(vararg selectors: (T) -> Any?): Comparator<T>
fun <T> compareByDescending(selector: (T) -> Any?): Comparator<T>
fun <T> Comparator<T>.thenBy(selector: (T) -> Any?): Comparator<T>
fun <T> Comparator<T>.thenByDescending(selector: (T) -> Any?): Comparator<T>
fun <T> Comparator<T>.thenComparing(selector: (T) -> Any?): Comparator<T>
fun <T> Comparator<T>.reversed(): Comparator<T>
fun <T> compareValues(a: T?, b: T?): Int
fun <T> naturalOrder(): Comparator<T>
fun <T> reverseOrder(): Comparator<T>
fun <T> nullsFirst(comparator: Comparator<T>): Comparator<T?>
fun <T> nullsLast(comparator: Comparator<T>): Comparator<T?>
fun <T : Comparable<T>> maxOf(a: T, vararg other: T): T
fun <T : Comparable<T>> minOf(a: T, vararg other: T): T
