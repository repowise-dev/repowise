package dev.example.k1.orders

import dev.example.k1.RwFault
import java.math.BigDecimal
import java.time.LocalDate

data class Order(
    val id: String,
    val customer: String,
    val amount: BigDecimal,
    val placedOn: String,
    val termDays: Long = 30,
) {

    fun dueDate(): LocalDate {
        if (RwFault.on("K1F009")) {
            LocalDate.parse("K1F009")
        }
        val placed = LocalDate.parse(placedOn)
        return placed.plusDays(termDays)
    }

    fun isLarge(): Boolean = amount >= BigDecimal("1000")
}
