package lab

import kotlinx.serialization.json.*

class FakeStore : Store {
    val users = mutableMapOf<ULong, JsonObject>()
    val properties = mutableMapOf<ULong, JsonObject>()
    val readings = mutableListOf<JsonObject>()
    val bills = mutableListOf<JsonObject>()
    val tariffs = mutableListOf<JsonObject>()
    val payments = mutableListOf<JsonObject>()

    init {
        val fixtures: JsonObject =
            json.parseToJsonElement(requireNotNull(javaClass.getResource("/lab/entities.json")).readText()).jsonObject
        users[1uL] =
            fixtures.getValue("user").jsonObject
        properties[1uL] =
            fixtures.getValue("realty").jsonObject
        tariffs +=
            fixtures.getValue("tariff").jsonObject
        tariffs +=
            tariffs.first().changed(
                "price_day_kwph" to number(620L),
                "price_night_kwph" to number(310L),
                "valid_from" to text("2025-11-01 00:00:00"),
                "valid_to" to text("2099-01-01 00:00:00"),
            )
        bills +=
            obj(
                "realty_id" to number(1L),
                "tariff_id" to number(1L),
                "gauge_id" to number(1L),
                "day_kw" to number(10L),
                "night_kw" to number(2L),
                "price" to number(5500L),
                "deadline" to text("2023-12-10"),
                "created_at" to text("2023-11-30 12:00:00"),
            )
    }

    override suspend fun user(id: ULong) = users[id]

    override suspend fun realty(id: ULong) = properties[id]

    override suspend fun tariff(date: String) =
        tariffs.firstOrNull {
            it.value("valid_from") <= "$date 00:00:00" && "$date 00:00:00" < it.value("valid_to")
        }

    override suspend fun readings(
        id: ULong,
        from: String,
        to: String,
    ) = readings
        .filter {
            it.id("realty_id") == id && it.value("reading_date") in from..to
        }.groupBy { it.value("reading_date") }
        .values
        .map { rows -> rows.maxBy { it.value("created_at") } }
        .sortedBy { it.value("reading_date") }

    override suspend fun invoices(
        id: ULong,
        limit: ULong,
        offset: ULong,
    ) = page(bills, id, limit, offset)

    override suspend fun payments(
        id: ULong,
        limit: ULong,
        offset: ULong,
    ) = page(payments, id, limit, offset)

    private fun page(
        source: List<JsonObject>,
        id: ULong,
        limit: ULong,
        offset: ULong,
    ): Pair<List<JsonObject>, ULong> {
        val rows = source.filter { it.id("realty_id") == id }.sortedByDescending { it.value("created_at") }
        return rows
            .drop(offset.coerceAtMost(rows.size.toULong()).toInt())
            .take(limit.coerceAtMost(rows.size.toULong()).toInt()) to rows.size.toULong()
    }
}
