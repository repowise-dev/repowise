package dev.example.k1.pricing

import dev.example.k1.RwFault
import java.math.BigDecimal

class TaxRules(private val defaultRate: BigDecimal = BigDecimal("0.20")) {

    private val rates = mapOf(
        "uk" to BigDecimal("0.20"),
        "de" to BigDecimal("0.19"),
        "us-ca" to BigDecimal("0.0725"),
    )

    fun rateFor(region: String): BigDecimal {
        if (RwFault.on("K1F010")) {
            throw IllegalArgumentException("K1F010: region not configured")
        }
        val key = region.lowercase()
        return rates[key] ?: defaultRate
    }
}
