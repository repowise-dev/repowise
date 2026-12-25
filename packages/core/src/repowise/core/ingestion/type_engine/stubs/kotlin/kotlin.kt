package kotlin

open class Any {
    open fun equals(other: Any?): Boolean
    open fun hashCode(): Int
    open fun toString(): String
}

class Nothing

object Unit

interface Annotation

interface Comparable<in T> {
    fun compareTo(other: T): Int
}

interface CharSequence {
    val length: Int
    fun get(index: Int): Char
    fun subSequence(startIndex: Int, endIndex: Int): CharSequence
}

abstract class Number {
    fun toDouble(): Double
    fun toFloat(): Float
    fun toLong(): Long
    fun toInt(): Int
    fun toShort(): Short
    fun toByte(): Byte
}

class Boolean : Comparable<Boolean> {
    fun not(): Boolean
    fun and(other: Boolean): Boolean
    fun or(other: Boolean): Boolean
    fun xor(other: Boolean): Boolean
}

class Byte : Number(), Comparable<Byte>

class Short : Number(), Comparable<Short>

class Int : Number(), Comparable<Int> {
    fun toChar(): Char
    fun shl(bitCount: Int): Int
    fun shr(bitCount: Int): Int
    fun ushr(bitCount: Int): Int
    fun and(other: Int): Int
    fun or(other: Int): Int
    fun xor(other: Int): Int
    fun inv(): Int
    companion object {
        val MAX_VALUE: Int
        val MIN_VALUE: Int
    }
}

class Long : Number(), Comparable<Long> {
    fun shl(bitCount: Int): Long
    fun shr(bitCount: Int): Long
    fun ushr(bitCount: Int): Long
    fun and(other: Long): Long
    fun or(other: Long): Long
    fun xor(other: Long): Long
    fun inv(): Long
    companion object {
        val MAX_VALUE: Long
        val MIN_VALUE: Long
    }
}

class Float : Number(), Comparable<Float>

class Double : Number(), Comparable<Double>

class UByte : Comparable<UByte>

class UShort : Comparable<UShort>

class UInt : Comparable<UInt>

class ULong : Comparable<ULong>

class Char : Comparable<Char> {
    val code: Int
    fun toInt(): Int
}

class String : Comparable<String>, CharSequence {
    companion object
}

class Array<T>(size: Int, init: (Int) -> T) {
    val size: Int
    fun get(index: Int): T
    fun set(index: Int, value: T)
    fun iterator(): Iterator<T>
}

class ByteArray(size: Int, init: (Int) -> Byte = {}) {
    val size: Int
    fun get(index: Int): Byte
    fun iterator(): Iterator<Byte>
}

class ShortArray(size: Int, init: (Int) -> Short = {}) {
    val size: Int
    fun get(index: Int): Short
    fun iterator(): Iterator<Short>
}

class IntArray(size: Int, init: (Int) -> Int = {}) {
    val size: Int
    fun get(index: Int): Int
    fun iterator(): Iterator<Int>
}

class LongArray(size: Int, init: (Int) -> Long = {}) {
    val size: Int
    fun get(index: Int): Long
    fun iterator(): Iterator<Long>
}

class FloatArray(size: Int, init: (Int) -> Float = {}) {
    val size: Int
    fun get(index: Int): Float
    fun iterator(): Iterator<Float>
}

class DoubleArray(size: Int, init: (Int) -> Double = {}) {
    val size: Int
    fun get(index: Int): Double
    fun iterator(): Iterator<Double>
}

class CharArray(size: Int, init: (Int) -> Char = {}) {
    val size: Int
    fun get(index: Int): Char
    fun iterator(): Iterator<Char>
}

class BooleanArray(size: Int, init: (Int) -> Boolean = {}) {
    val size: Int
    fun get(index: Int): Boolean
    fun iterator(): Iterator<Boolean>
}

abstract class Enum<E> : Comparable<E> {
    val name: String
    val ordinal: Int
    val declaringJavaClass: Class<E>
}

open class Throwable(message: String? = null, cause: Throwable? = null) {
    open val message: String?
    open val cause: Throwable?
    val localizedMessage: String?
    val stackTrace: Array<StackTraceElement>
    fun printStackTrace()
    fun addSuppressed(exception: Throwable)
    fun initCause(cause: Throwable): Throwable
}

open class Exception(message: String? = null, cause: Throwable? = null) : Throwable(message, cause)

open class Error(message: String? = null, cause: Throwable? = null) : Throwable(message, cause)

open class RuntimeException(message: String? = null, cause: Throwable? = null) : Exception(message, cause)

open class IllegalArgumentException(message: String? = null, cause: Throwable? = null) : RuntimeException(message, cause)

open class IllegalStateException(message: String? = null, cause: Throwable? = null) : RuntimeException(message, cause)

open class IndexOutOfBoundsException(message: String? = null) : RuntimeException(message)

open class UnsupportedOperationException(message: String? = null, cause: Throwable? = null) : RuntimeException(message, cause)

open class ArithmeticException(message: String? = null) : RuntimeException(message)

open class NumberFormatException(message: String? = null) : IllegalArgumentException(message)

open class NullPointerException(message: String? = null) : RuntimeException(message)

open class ClassCastException(message: String? = null) : RuntimeException(message)

open class AssertionError(message: Any? = null, cause: Throwable? = null) : Error(message, cause)

open class NoSuchElementException(message: String? = null) : RuntimeException(message)

open class ConcurrentModificationException(message: String? = null) : RuntimeException(message)

class NotImplementedError(message: String = "") : Error(message)

interface AutoCloseable {
    fun close()
}

interface Lazy<out T> {
    val value: T
    fun isInitialized(): Boolean
}

class Pair<out A, out B>(val first: A, val second: B) {
    fun component1(): A
    fun component2(): B
    fun copy(first: A = null, second: B = null): Pair<A, B>
}

class Triple<out A, out B, out C>(val first: A, val second: B, val third: C) {
    fun component1(): A
    fun component2(): B
    fun component3(): C
}

class Result<out T> {
    val isSuccess: Boolean
    val isFailure: Boolean
    fun getOrNull(): T?
    fun exceptionOrNull(): Throwable?
    companion object {
        fun <T> success(value: T): Result<T>
        fun <T> failure(exception: Throwable): Result<T>
    }
}

fun <T> Result<T>.getOrThrow(): T
fun <T> Result<T>.getOrElse(onFailure: (Throwable) -> T): T
fun <T> Result<T>.getOrDefault(defaultValue: T): T
fun <T, R> Result<T>.fold(onSuccess: (T) -> R, onFailure: (Throwable) -> R): R
fun <T, R> Result<T>.map(transform: (T) -> R): Result<R>
fun <T, R> Result<T>.mapCatching(transform: (T) -> R): Result<R>
fun <T> Result<T>.recover(transform: (Throwable) -> T): Result<T>
fun <T> Result<T>.recoverCatching(transform: (Throwable) -> T): Result<T>
fun <T> Result<T>.onSuccess(action: (T) -> Unit): Result<T>
fun <T> Result<T>.onFailure(action: (Throwable) -> Unit): Result<T>
fun <R> runCatching(block: () -> R): Result<R>
fun <T, R> T.runCatching(block: T.() -> R): Result<R>

fun <R> run(block: () -> R): R
fun <T, R> T.run(block: T.() -> R): R
fun <T, R> with(receiver: T, block: T.() -> R): R
fun <T> T.apply(block: T.() -> Unit): T
fun <T> T.also(block: (T) -> Unit): T
fun <T, R> T.let(block: (T) -> R): R
fun <T> T.takeIf(predicate: (T) -> Boolean): T
fun <T> T.takeUnless(predicate: (T) -> Boolean): T
fun repeat(times: Int, action: (Int) -> Unit)

infix fun <A, B> A.to(that: B): Pair<A, B>
fun <T> Pair<T, T>.toList(): List<T>
fun <T> Triple<T, T, T>.toList(): List<T>
fun <T> lazy(initializer: () -> T): Lazy<T>
fun <T> lazy(mode: LazyThreadSafetyMode, initializer: () -> T): Lazy<T>
fun <T> lazy(lock: Any?, initializer: () -> T): Lazy<T>
fun <T> lazyOf(value: T): Lazy<T>
operator fun <T> Lazy<T>.getValue(thisRef: Any?, property: KProperty<*>): T
fun <T : AutoCloseable?, R> T.use(block: (T) -> R): R

enum class LazyThreadSafetyMode {
    SYNCHRONIZED,
    PUBLICATION,
    NONE
}

fun error(message: Any): Nothing
fun TODO(reason: String = ""): Nothing
fun require(value: Boolean, lazyMessage: () -> Any = {})
fun check(value: Boolean, lazyMessage: () -> Any = {})
fun <T> requireNotNull(value: T?, lazyMessage: () -> Any = {}): T
fun <T> checkNotNull(value: T?, lazyMessage: () -> Any = {}): T
fun assert(value: Boolean, lazyMessage: () -> Any = {})
fun <R> synchronized(lock: Any, block: () -> R): R

fun <T> arrayOf(vararg elements: T): Array<T>
fun <T> arrayOfNulls(size: Int): Array<T?>
fun <T> emptyArray(): Array<T>
fun byteArrayOf(vararg elements: Byte): ByteArray
fun shortArrayOf(vararg elements: Short): ShortArray
fun intArrayOf(vararg elements: Int): IntArray
fun longArrayOf(vararg elements: Long): LongArray
fun floatArrayOf(vararg elements: Float): FloatArray
fun doubleArrayOf(vararg elements: Double): DoubleArray
fun charArrayOf(vararg elements: Char): CharArray
fun booleanArrayOf(vararg elements: Boolean): BooleanArray
fun <E> enumValues(): Array<E>
fun <E> enumValueOf(name: String): E

fun Throwable.stackTraceToString(): String
fun Throwable.printStackTrace()
val Throwable.suppressedExceptions: List<Throwable>

fun Number.toUInt(): UInt
fun Number.toULong(): ULong
fun Number.toUShort(): UShort
fun Number.toUByte(): UByte
fun Double.isNaN(): Boolean
fun Double.isInfinite(): Boolean
fun Double.isFinite(): Boolean
fun Float.isNaN(): Boolean
