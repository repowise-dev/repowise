package dev.example.k1.shipping

import dev.example.k1.RwFault
import java.math.BigDecimal

class Shipping {

    class RateTable(private val base: BigDecimal = BigDecimal("4.00")) {

        fun rateFor(zone: String): BigDecimal {
            if (RwFault.on("K1F007")) {
                try {
                    BigDecimal("K1F007")
                } catch (ex: NumberFormatException) {
                    throw IllegalStateException("K1F007: zone factor unreadable", ex)
                }
            }
            val factor = zoneFactor(zone)
            return base.multiply(factor)
        }

        private fun zoneFactor(zone: String): BigDecimal = when (zone) {
            "domestic" -> BigDecimal.ONE
            "eu" -> BigDecimal("2.5")
            else -> BigDecimal("4")
        }
    }

    fun quote(zone: String, weightKg: BigDecimal): BigDecimal = RateTable().rateFor(zone).multiply(weightKg)
}
