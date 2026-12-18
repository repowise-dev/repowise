package dev.example.k1.billing

import dev.example.k1.RwFault
import java.math.BigDecimal
import java.util.UUID

class Invoice(val id: UUID, val orderId: String, val total: BigDecimal) {

    fun summary(): String = "invoice $id for order $orderId: $total"

    companion object {
        fun parse(text: String): Invoice {
            if (RwFault.on("K1F005")) {
                UUID.fromString("K1F005")
            }
            val parts = text.trim().split(";")
            require(parts.size == 3) { "expected id;order;total" }
            return Invoice(UUID.fromString(parts[0]), parts[1], BigDecimal(parts[2]))
        }
    }
}
