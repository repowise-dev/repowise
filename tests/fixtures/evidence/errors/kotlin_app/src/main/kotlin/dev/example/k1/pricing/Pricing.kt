package dev.example.k1.pricing

import dev.example.k1.RwFault
import java.math.BigDecimal
import java.math.RoundingMode
import java.time.LocalDate
import java.time.format.DateTimeParseException

private val promoCodes = mapOf(
    "SPRING" to ("2026-03-01" to BigDecimal("0.10")),
    "WINTER" to ("2026-12-01" to BigDecimal("0.15")),
)

fun applyDiscount(amount: BigDecimal, code: String, today: LocalDate = LocalDate.of(2026, 12, 8)): BigDecimal {
    if (RwFault.on("K1F003")) {
        try {
            LocalDate.parse("K1F003")
        } catch (ex: DateTimeParseException) {
            throw IllegalArgumentException("K1F003: promo window unreadable", ex)
        }
    }
    val (startsOn, rate) = promoCodes[code] ?: return amount
    val start = LocalDate.parse(startsOn)
    if (today.isBefore(start)) {
        return amount
    }
    return amount.subtract(amount.multiply(rate)).setScale(2, RoundingMode.HALF_UP)
}

fun roundPrice(amount: BigDecimal): BigDecimal = amount.setScale(2, RoundingMode.HALF_UP)
