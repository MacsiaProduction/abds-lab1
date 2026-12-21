package lab

import kotlinx.coroutines.delay
import kotlinx.serialization.json.JsonObject
import org.apache.kafka.clients.producer.KafkaProducer
import org.apache.kafka.clients.producer.ProducerRecord
import org.apache.kafka.common.serialization.StringSerializer
import java.time.LocalDate

private data class Counter(
    val gauge: ULong,
    val day: ULong,
    val night: ULong,
)

internal fun shardFor(realty: ULong): ULong {
    require(realty > 0uL)
    return (realty - 1uL) % 3uL + 1uL
}

internal fun paymentsFor(invoice: JsonObject): List<JsonObject> {
    val realty = invoice.id("realty_id")
    val price = invoice.id("price")
    val amounts =
        when (realty % 10uL) {
            0uL -> emptyList()
            8uL, 9uL -> if (price >= 3uL) listOf(price / 3uL, price / 3uL) else listOf(price)
            else -> listOf(price)
        }
    val deadline = LocalDate.parse(invoice.value("deadline"))
    return amounts.mapIndexed { index, amount ->
        obj(
            "realty_id" to number(realty),
            "user_id" to invoice.getValue("user_id"),
            "price" to number(amount),
            "invoice_deadline" to text(deadline.toString()),
            "created_at" to text("${deadline.withDayOfMonth(index + 1)} 12:00:00"),
        )
    }
}

private fun record(
    stream: String,
    data: JsonObject,
) = ProducerRecord<String, String>("${stream}_shard${shardFor(data.id("realty_id"))}", data.toString())

suspend fun stream(
    db: ClickHouse,
    bootstrapServers: String,
) {
    val serializer = StringSerializer()
    val settings =
        mapOf(
            "bootstrap.servers" to bootstrapServers,
            "acks" to "all",
            "enable.idempotence" to "true",
            "linger.ms" to "20",
            "batch.size" to "65536",
            "compression.type" to "gzip",
        )
    val counters = mutableMapOf<ULong, Counter>()
    var due = emptyList<JsonObject>()
    KafkaProducer(settings, serializer, serializer).use { producer ->
        repeat(MONTHS) { offset ->
            val month = firstMonth.plusMonths(offset.toLong())
            val invoices = db.invoicesFor(month)
            check(invoices.isNotEmpty()) { "No invoices for $month. Run make setup before streaming." }
            val days = month.lengthOfMonth().toULong()
            for (day in 1..month.lengthOfMonth()) {
                val date = month.atDay(day)
                val sent =
                    invoices.flatMap { invoice ->
                        val realty = invoice.id("realty_id")
                        val gauge = invoice.id("gauge_id")
                        val previous = counters[realty]?.takeIf { it.gauge == gauge }
                        val current =
                            Counter(
                                gauge,
                                (previous?.day ?: 0uL) + invoice.id("day_kw") / days,
                                (previous?.night ?: 0uL) + invoice.id("night_kw") / days,
                            )
                        counters[realty] = current
                        val reading =
                            invoice
                                .project("realty_id", "user_id", "tariff_id", "gauge_id")
                                .changed(
                                    "reading_date" to text(date.toString()),
                                    "day_kw" to number(current.day),
                                    "night_kw" to number(current.night),
                                    "created_at" to text("$date 12:00:00"),
                                )
                        if ((realty - 1uL) % 100uL < 3uL) {
                            val original =
                                reading.changed(
                                    "day_kw" to number(current.day - 1uL),
                                    "night_kw" to number(current.night - 1uL),
                                )
                            listOf(
                                producer.send(record("gauges", original)),
                                producer.send(record("gauges", reading.changed("created_at" to text("$date 12:00:01")))),
                            )
                        } else {
                            listOf(producer.send(record("gauges", reading)))
                        }
                    }
                val paid = if (day == 1) due.map { producer.send(record("payments", it)) } else emptyList()
                (sent + paid).forEach { it.get() }
                delay(100)
            }
            due = invoices.flatMap(::paymentsFor)
        }
        due.map { producer.send(record("payments", it)) }.forEach { it.get() }
    }
}
