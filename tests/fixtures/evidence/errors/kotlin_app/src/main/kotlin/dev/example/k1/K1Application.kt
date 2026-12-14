package dev.example.k1

import org.springframework.boot.autoconfigure.SpringBootApplication
import org.springframework.boot.runApplication

@SpringBootApplication
class K1Application

fun main(args: Array<String>) {
    runApplication<K1Application>(*args)
}
