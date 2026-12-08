package app.orchard.tv.ui.parental

import app.orchard.tv.parental.ParentalStore
import androidx.compose.runtime.Composable
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.AnnotatedString
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontWeight
import app.orchard.tv.R
import app.orchard.tv.ui.theme.Palette

/**
 * The readings and phrases the parental module writes, in one place: the settings page and the lock
 * screen both need them, and two copies of "2 小时 15 分钟" drift apart.
 */

/** A count of minutes as the module writes it: 不限, 45 分钟, 2 小时, 2 小时 15 分钟. */
@Composable
internal fun durationText(minutes: Int): String = when {
    minutes <= 0 -> stringResource(R.string.parental_unlimited)
    minutes < 60 -> stringResource(R.string.parental_minutes, minutes)
    minutes % 60 == 0 -> stringResource(R.string.parental_hours, minutes / 60)
    else -> stringResource(R.string.parental_hours_minutes, minutes / 60, minutes % 60)
}

/**
 * A *budget* rather than a counter: since 2026-12-08 the day's two ends have names of their own, so
 * the daily rows and the lock screen cannot say 不限 for a day that has no time in it at all. The
 * session and interval budgets keep [durationText] — only the day was redefined.
 */
@Composable
internal fun dailyText(minutes: Int): String = when {
    minutes <= 0 -> stringResource(R.string.parental_nowatch)
    minutes >= ParentalStore.NO_LIMIT_MINUTES -> stringResource(R.string.parental_unlimited)
    else -> durationText(minutes)
}

/**
 * A *counter*: 0 is 0 分钟. [durationText] cannot say that — a budget of 0 is 不限 — and "今天已看
 * 不限" is what a lock screen said before the two were told apart (2026-12-08).
 */
@Composable
internal fun elapsedText(minutes: Int): String = when {
    minutes < 60 -> stringResource(R.string.parental_minutes, minutes)
    minutes % 60 == 0 -> stringResource(R.string.parental_hours, minutes / 60)
    else -> stringResource(R.string.parental_hours_minutes, minutes / 60, minutes % 60)
}

@Composable
internal fun elapsedText(millis: Long): String = elapsedText((millis / 60_000L).toInt())

/** The same, from a counter: whole minutes, rounded down, so a minute is not shown before it is up. */
@Composable
internal fun durationText(millis: Long): String = durationText((millis / 60_000L).toInt())

/**
 * The lock screen's countdown, m:ss — and h:mm past an hour.
 *
 * **No seconds once an interval is hours long** (2026-11-28): the ring is 152dp and the reading sits
 * inside it, so `1:59:30` ran out through the ring's own edge on a television. Dropping the seconds
 * above an hour keeps the digits inside the circle and costs nothing — at two hours left, the minute
 * is the only digit anyone reads.
 */
@Composable
internal fun clockText(seconds: Int): String {
    val s = seconds.coerceAtLeast(0)
    return if (s >= 3600) {
        stringResource(R.string.parental_clock_hours, s / 3600, s % 3600 / 60)
    } else {
        stringResource(R.string.parental_clock, s / 60, s % 60)
    }
}

/**
 * A sentence with the numbers that matter picked out in white, the way the prototype writes the lock
 * screen's reason: 今天已看 **2 小时 15 分钟**，上限 **2 小时**. The markers sit in the string, so a
 * translation decides where the emphasis goes; the alternative — styling whatever looks like a
 * duration — reads "2 小时" out of "2 小时 15 分钟" and lights up the wrong half of the sentence.
 *
 * Asterisks rather than `<b>`: Android's own string resources eat `<b>` before Compose ever sees the
 * text, and the marker would have to be written differently in each of the five languages' files.
 */
internal fun emphasised(text: String): AnnotatedString = buildAnnotatedString {
    var rest = text
    while (rest.isNotEmpty()) {
        val open = rest.indexOf(MARK)
        if (open < 0) { append(rest); return@buildAnnotatedString }
        append(rest.substring(0, open))
        val close = rest.indexOf(MARK, open + 1)
        val end = if (close < 0) rest.length else close
        pushStyle(SpanStyle(color = Palette.Label, fontWeight = FontWeight.W600))
        append(rest.substring(open + 1, end))
        pop()
        rest = if (close < 0) "" else rest.substring(close + 1)
    }
}

/** The marker [emphasised] reads; one character, so a translator can see it and keep it in pairs. */
private const val MARK = "*"
