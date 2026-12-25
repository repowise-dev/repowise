package kotlin.text

interface Appendable {
    fun append(value: Any?): Appendable
}

class StringBuilder(content: Any? = null) : CharSequence, Appendable {
    fun append(value: Any?): StringBuilder
    fun append(value: Any?, startIndex: Int, endIndex: Int): StringBuilder
    fun insert(index: Int, value: Any?): StringBuilder
    fun deleteCharAt(index: Int): StringBuilder
    fun reverse(): StringBuilder
    fun setLength(newLength: Int)
    fun capacity(): Int
}

class Regex(pattern: String, option: Any? = null) {
    val pattern: String
    fun matches(input: CharSequence): Boolean
    fun containsMatchIn(input: CharSequence): Boolean
    fun find(input: CharSequence, startIndex: Int = 0): MatchResult?
    fun findAll(input: CharSequence, startIndex: Int = 0): Sequence<MatchResult>
    fun matchEntire(input: CharSequence): MatchResult?
    fun matchAt(input: CharSequence, index: Int): MatchResult?
    fun replace(input: CharSequence, replacement: String): String
    fun replace(input: CharSequence, transform: (MatchResult) -> CharSequence): String
    fun replaceFirst(input: CharSequence, replacement: String): String
    fun split(input: CharSequence, limit: Int = 0): List<String>
    companion object {
        fun escape(literal: String): String
    }
}

interface MatchResult {
    val value: String
    val range: IntRange
    val groups: MatchGroupCollection
    val groupValues: List<String>
    val destructured: Destructured
    fun next(): MatchResult?
    class Destructured {
        fun component1(): String
        fun component2(): String
        fun component3(): String
        fun component4(): String
        fun component5(): String
        fun toList(): List<String>
    }
}

class MatchGroup(val value: String, val range: IntRange)

interface MatchGroupCollection : Collection<MatchGroup?> {
    fun get(index: Int): MatchGroup?
}

class Charset

object Charsets {
    val UTF_8: Charset
    val US_ASCII: Charset
    val ISO_8859_1: Charset
    val UTF_16: Charset
}

fun buildString(capacity: Int = 0, builderAction: StringBuilder.() -> Unit): String
fun StringBuilder.appendLine(value: Any? = null): StringBuilder
fun StringBuilder.clear(): StringBuilder
fun CharSequence.isEmpty(): Boolean
fun CharSequence.isNotEmpty(): Boolean
fun CharSequence.isBlank(): Boolean
fun CharSequence.isNotBlank(): Boolean
fun CharSequence?.isNullOrEmpty(): Boolean
fun CharSequence?.isNullOrBlank(): Boolean
fun <C, R> C.ifBlank(defaultValue: () -> R): C
fun <C, R> C.ifEmpty(defaultValue: () -> R): C
fun String?.orEmpty(): String
fun String.trim(predicate: (Char) -> Boolean = {}): String
fun String.trim(vararg chars: Char): String
fun CharSequence.trim(): CharSequence
fun String.trimStart(vararg chars: Char): String
fun String.trimEnd(vararg chars: Char): String
fun String.trimIndent(): String
fun String.trimMargin(marginPrefix: String = ""): String
fun String.prependIndent(indent: String = ""): String
fun String.lowercase(locale: Any? = null): String
fun String.uppercase(locale: Any? = null): String
fun String.toLowerCase(locale: Any? = null): String
fun String.toUpperCase(locale: Any? = null): String
fun String.capitalize(): String
fun String.decapitalize(): String
fun String.replaceFirstChar(transform: (Char) -> CharSequence): String
fun String.replace(oldValue: String, newValue: String, ignoreCase: Boolean = false): String
fun String.replace(oldChar: Char, newChar: Char, ignoreCase: Boolean = false): String
fun CharSequence.replace(regex: Regex, replacement: String): String
fun CharSequence.replace(regex: Regex, transform: (MatchResult) -> CharSequence): String
fun CharSequence.replaceFirst(oldValue: Any, newValue: String): String
fun String.replaceBefore(delimiter: String, replacement: String): String
fun String.replaceAfter(delimiter: String, replacement: String): String
fun CharSequence.split(vararg delimiters: String, ignoreCase: Boolean = false, limit: Int = 0): List<String>
fun CharSequence.split(vararg delimiters: Char, ignoreCase: Boolean = false, limit: Int = 0): List<String>
fun CharSequence.split(regex: Regex, limit: Int = 0): List<String>
fun CharSequence.splitToSequence(vararg delimiters: String, limit: Int = 0): Sequence<String>
fun CharSequence.lines(): List<String>
fun CharSequence.lineSequence(): Sequence<String>
fun CharSequence.startsWith(prefix: Any, ignoreCase: Boolean = false): Boolean
fun CharSequence.endsWith(suffix: Any, ignoreCase: Boolean = false): Boolean
fun CharSequence.contains(other: Any, ignoreCase: Boolean = false): Boolean
fun CharSequence.matches(regex: Regex): Boolean
fun CharSequence.indexOf(string: Any, startIndex: Int = 0, ignoreCase: Boolean = false): Int
fun CharSequence.lastIndexOf(string: Any, startIndex: Int = 0, ignoreCase: Boolean = false): Int
fun CharSequence.indexOfFirst(predicate: (Char) -> Boolean): Int
fun CharSequence.indexOfLast(predicate: (Char) -> Boolean): Int
fun CharSequence.indexOfAny(chars: Any, startIndex: Int = 0): Int
fun String.equals(other: String?, ignoreCase: Boolean = false): Boolean
fun String.compareTo(other: String, ignoreCase: Boolean = false): Int
fun String.substring(startIndex: Int, endIndex: Int = 0): String
fun String.substring(range: IntRange): String
fun String.substringBefore(delimiter: Any, missingDelimiterValue: String = ""): String
fun String.substringAfter(delimiter: Any, missingDelimiterValue: String = ""): String
fun String.substringBeforeLast(delimiter: Any, missingDelimiterValue: String = ""): String
fun String.substringAfterLast(delimiter: Any, missingDelimiterValue: String = ""): String
fun String.removePrefix(prefix: CharSequence): String
fun String.removeSuffix(suffix: CharSequence): String
fun String.removeSurrounding(delimiter: CharSequence, suffix: CharSequence = ""): String
fun String.removeRange(startIndex: Any, endIndex: Int = 0): String
fun String.padStart(length: Int, padChar: Char = ' '): String
fun String.padEnd(length: Int, padChar: Char = ' '): String
fun CharSequence.repeat(n: Int): String
fun String.reversed(): String
fun String.format(vararg args: Any?): String
fun String.drop(n: Int): String
fun String.dropLast(n: Int): String
fun String.dropWhile(predicate: (Char) -> Boolean): String
fun String.take(n: Int): String
fun String.takeLast(n: Int): String
fun String.takeWhile(predicate: (Char) -> Boolean): String
fun String.takeLastWhile(predicate: (Char) -> Boolean): String
fun String.filter(predicate: (Char) -> Boolean): String
fun String.filterNot(predicate: (Char) -> Boolean): String
fun <R> CharSequence.map(transform: (Char) -> R): List<R>
fun <R> CharSequence.mapIndexed(transform: (Int, Char) -> R): List<R>
fun CharSequence.forEach(action: (Char) -> Unit)
fun CharSequence.forEachIndexed(action: (Int, Char) -> Unit)
fun CharSequence.any(predicate: (Char) -> Boolean = {}): Boolean
fun CharSequence.all(predicate: (Char) -> Boolean): Boolean
fun CharSequence.none(predicate: (Char) -> Boolean = {}): Boolean
fun CharSequence.count(predicate: (Char) -> Boolean = {}): Int
fun CharSequence.first(predicate: (Char) -> Boolean = {}): Char
fun CharSequence.firstOrNull(predicate: (Char) -> Boolean = {}): Char?
fun CharSequence.last(predicate: (Char) -> Boolean = {}): Char
fun CharSequence.lastOrNull(predicate: (Char) -> Boolean = {}): Char?
fun CharSequence.single(): Char
fun CharSequence.getOrNull(index: Int): Char?
fun CharSequence.chunked(size: Int): List<String>
fun CharSequence.toList(): List<Char>
fun CharSequence.toSet(): Set<Char>
fun CharSequence.withIndex(): Iterable<IndexedValue<Char>>
fun CharSequence.iterator(): Iterator<Char>
val CharSequence.indices: IntRange
val CharSequence.lastIndex: Int
fun String.toInt(radix: Int = 10): Int
fun String.toIntOrNull(radix: Int = 10): Int?
fun String.toLong(radix: Int = 10): Long
fun String.toLongOrNull(radix: Int = 10): Long?
fun String.toShort(radix: Int = 10): Short
fun String.toByte(radix: Int = 10): Byte
fun String.toFloat(): Float
fun String.toFloatOrNull(): Float?
fun String.toDouble(): Double
fun String.toDoubleOrNull(): Double?
fun String?.toBoolean(): Boolean
fun String.toBooleanStrict(): Boolean
fun String.toBooleanStrictOrNull(): Boolean?
fun String.toRegex(option: Any? = null): Regex
fun String.toByteArray(charset: Charset = Charsets): ByteArray
fun String.encodeToByteArray(startIndex: Int = 0, endIndex: Int = 0): ByteArray
fun String.toCharArray(): CharArray
fun ByteArray.decodeToString(startIndex: Int = 0, endIndex: Int = 0): String
fun ByteArray.toString(charset: Charset): String
fun CharArray.concatToString(): String
fun String.intern(): String
fun String.codePointAt(index: Int): Int
fun Char.isDigit(): Boolean
fun Char.isLetter(): Boolean
fun Char.isLetterOrDigit(): Boolean
fun Char.isWhitespace(): Boolean
fun Char.isUpperCase(): Boolean
fun Char.isLowerCase(): Boolean
fun Char.uppercaseChar(): Char
fun Char.lowercaseChar(): Char
fun Char.uppercase(): String
fun Char.lowercase(): String
fun Char.titlecase(locale: Any? = null): String
fun Char.digitToInt(radix: Int = 10): Int
fun Int.toString(radix: Int): String
fun Long.toString(radix: Int): String
