package kotlin.ranges

interface ClosedRange<T> {
    val start: T
    val endInclusive: T
}

open class IntProgression : Iterable<Int> {
    val first: Int
    val last: Int
    val step: Int
}

open class LongProgression : Iterable<Long> {
    val first: Long
    val last: Long
    val step: Long
}

open class CharProgression : Iterable<Char> {
    val first: Char
    val last: Char
}

class IntRange(start: Int, endInclusive: Int) : IntProgression(), ClosedRange<Int>

class LongRange(start: Long, endInclusive: Long) : LongProgression(), ClosedRange<Long>

class CharRange(start: Char, endInclusive: Char) : CharProgression(), ClosedRange<Char>

infix fun Int.until(to: Int): IntRange
infix fun Int.until(to: Long): LongRange
infix fun Long.until(to: Long): LongRange
infix fun Long.until(to: Int): LongRange
infix fun Char.until(to: Char): CharRange
infix fun Int.downTo(to: Int): IntProgression
infix fun Long.downTo(to: Long): LongProgression
infix fun IntProgression.step(step: Int): IntProgression
infix fun LongProgression.step(step: Long): LongProgression
fun IntProgression.reversed(): IntProgression
fun LongProgression.reversed(): LongProgression
fun <T : Comparable<T>> T.coerceAtLeast(minimumValue: T): T
fun <T : Comparable<T>> T.coerceAtMost(maximumValue: T): T
fun <T : Comparable<T>> T.coerceIn(minimumValue: T, maximumValue: T): T
fun <T : Comparable<T>> T.coerceIn(range: ClosedRange<T>): T
fun <T : Comparable<T>> T.rangeTo(that: T): ClosedRange<T>
fun IntRange.random(): Int
