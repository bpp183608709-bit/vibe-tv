package app.orchard.tv.parental

import android.content.Context
import androidx.core.content.edit
import java.security.MessageDigest
import java.time.Instant
import java.time.ZoneId
import app.orchard.tv.BuildConfig

/**
 * What the parental module keeps between runs: the three limits, the counters, and the password.
 *
 * docs/PARENTAL.md is the spec. The fields follow from three rules there:
 *
 *  - **The day is a local date, turning over at 04:00.** Counters are stamped with it, so a new day
 *    starts from the configured budgets rather than from what was watched yesterday (P1-2). A
 *    countdown that is running when the date changes is kept: the wait was already spent. Four in
 *    the morning rather than midnight is the 2026-11-11 decision ([dayKey]).
 *  - **The countdown's deadline is wall-clock here**, because [WatchTimer] ticks with
 *    elapsedRealtime, which restarts at boot. Wall clock is used for that one difference and for
 *    the date, never for counting: turning the TV's clock back cannot give anyone more time today,
 *    it can only make one countdown end sooner or later.
 *  - **"Extended" is kept apart from the budget.** The settings page's value stays what it is, and
 *    what the password added today is cleared at roll-over.
 */
class ParentalStore(context: Context) {

    private val prefs = context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

    /**
     * The three settings, in minutes. 0 for the daily or the session one means no limit.
     *
     * **The daily budget is seven numbers, Monday first** (2026-12-06): a home where Friday evening
     * is not a school night wants a different Friday. [dailyMinutes] is Monday's value — it is the
     * number the wire protocol and the older phone page know, and it is kept equal to
     * [dailyByWeekday]`[0]` by every function here. Everything that asks "how much today" goes
     * through [dailyMsFor]; nothing should read [dailyMinutes] for that any more.
     */
    data class Limits(
        val dailyMinutes: Int = 0,
        val sessionMinutes: Int = 0,
        val intervalMinutes: Int = INTERVAL_MIN_MINUTES,
        /**
         * Seven days' daily budgets, Monday first, in minutes (0 = no limit). Size 7 always: the
         * store, the phone page and the protocol all index it by ISO weekday.
         */
        val dailyByWeekday: List<Int> = List(WEEK_DAYS) { dailyMinutes },
        /**
         * 答题加时 (2026-12-07): what one passed group is worth, and the most a day may pay out.
         * 0 for either turns the exchange off — the lock screen then offers only the password. The
         * server is what actually pays, but it is told these numbers by the same config, so a
         * television that shows 15 must be quoting 15.
         */
        val quizAwardMinutes: Int = 30,
        val quizAwardDailyMinutes: Int = 90,
    ) {
        val dailyMs: Long get() = dailyMinutes * 60_000L
        val awardMs: Long get() = quizAwardMinutes * 60_000L
        val awardPerDayMs: Long get() = quizAwardDailyMinutes * 60_000L

        /** Passed groups the day pays for: three at most, fewer when the ceiling runs out first. */
        val awardGroups: Int
            get() = when {
                quizAwardMinutes <= 0 || quizAwardDailyMinutes <= 0 -> 0
                else -> minOf(MAX_SUCCESS_PER_DAY, quizAwardDailyMinutes / quizAwardMinutes)
            }
        val sessionMs: Long get() = sessionMinutes * 60_000L
        val intervalMs: Long get() = intervalMinutes * 60_000L

        /** Monday's budget, which is what [dailyMinutes] mirrors. */
        fun dailyMinutesFor(weekday: Int): Int = dailyByWeekday[dayIndex(weekday)]

        fun dailyMsFor(weekday: Int): Long = dailyMinutesFor(weekday) * 60_000L

        /** Whatever the settings page hands over is made to fit the ranges it offers. */
        fun clamped() = Limits(
            sessionMinutes = sessionMinutes.coerceIn(0, MAX_SESSION_MINUTES),
            intervalMinutes = intervalMinutes.coerceIn(INTERVAL_MIN_MINUTES, MAX_INTERVAL_MINUTES),
            dailyByWeekday = normalisedDays().map { it.coerceIn(0, MAX_DAILY_MINUTES) },
            quizAwardMinutes = quizAwardMinutes.coerceIn(0, MAX_AWARD_MINUTES),
            quizAwardDailyMinutes = quizAwardDailyMinutes.coerceIn(0, MAX_AWARD_DAILY_MINUTES),
        ).let { it.copy(dailyMinutes = it.dailyByWeekday[0]) }

        /** Seven entries whatever was handed in: a short list would index out of bounds later. */
        private fun normalisedDays(): List<Int> =
            if (dailyByWeekday.size == WEEK_DAYS) dailyByWeekday
            else List(WEEK_DAYS) { dailyByWeekday.getOrElse(it) { 0 } }

        // ---- what one press of ← or → does on the settings page ----
        //
        // These are here rather than in the panel because they are the part with the awkward
        // corners (0 means "no limit", the day's top is 12 hours, the interval has no 0) and they
        // can be read and tested without a screen.

        /**
         * A whole hour either way for one day of the week (ISO: 1 = Monday). Out of 0 — "no
         * limit" — → gives a quarter of an hour, which is the first stop the panel has (spec,
         * 界面: 0h0m must stay reachable and leaving it must not mean jumping to 1 hour to get 15
         * minutes); ← has nowhere to go.
         */
        fun withDailyHours(delta: Int, weekday: Int = MONDAY): Limits {
            if (delta == 0) return this
            return withDay(weekday, steppedHours(dailyMinutesFor(weekday), delta))
        }

        /**
         * One press takes the minutes half to its next stop: 45, 30, 15, 1, and out to 0 — "no
         * limit". The 1 is not a limit a home keeps. It is there because one minute is enough to
         * reach the lock screen, which is how 「去做题，换时长」 gets walked through without sitting
         * through a quarter of an hour of video first (docs/PARENTAL.md, 设置项).
         */
        fun withDailyMinutes(delta: Int, weekday: Int = MONDAY): Limits {
            if (delta == 0) return this
            return withDay(weekday, steppedMinutes(dailyMinutesFor(weekday), delta))
        }

        /** The same budget for all seven days, for a page that offers one number (the probe, tests). */
        fun withEveryDay(minutes: Int): Limits {
            val each = minutes.coerceIn(0, MAX_DAILY_MINUTES)
            return copy(dailyMinutes = each, dailyByWeekday = List(WEEK_DAYS) { each })
        }

        private fun steppedHours(minutes: Int, delta: Int): Int {
            if (minutes == 0) return if (delta > 0) 15 else 0
            val hours = (minutes / 60 + delta).coerceIn(0, MAX_HOURS)
            // Twelve hours is the top: a quarter of an hour does not fit after it, and the store
            // would clamp 12h45m down to 12h behind the panel's back. The same goes for the minute
            // stop: it lives inside the first hour only, and carrying 1 up would leave the panel
            // showing 1h1m — a value neither half can produce by stepping.
            val quarter = minutes % 60
            val rest = if (hours == MAX_HOURS || quarter == 1) 0 else quarter
            return (hours * 60 + rest).coerceAtMost(MAX_DAILY_MINUTES)
        }

        private fun steppedMinutes(minutes: Int, delta: Int): Int {
            val hours = minutes / 60
            val stops = when {
                hours >= MAX_HOURS -> DAILY_MINUTES_AT_THE_TOP
                hours == 0 -> DAILY_MINUTES_FIRST_HOUR
                else -> DAILY_MINUTES_LATER
            }
            // The nearest stop at or below what is stored, so a value written from the phone that
            // falls between two stops still moves in the direction the press asks for.
            val at = stops.indexOfLast { it <= minutes % 60 }.coerceAtLeast(0)
            val next = stops[(at + delta).coerceIn(0, stops.lastIndex)]
            return hours * 60 + next
        }

        /** One day set outright, for a control that works out the new value itself. */
        fun withDaily(weekday: Int, minutes: Int): Limits = withDay(weekday, minutes)

        /** One day rewritten, with [dailyMinutes] carried along so the two cannot disagree. */
        private fun withDay(weekday: Int, minutes: Int): Limits {
            val days = normalisedDays().toMutableList()
            days[dayIndex(weekday)] = minutes.coerceIn(0, MAX_DAILY_MINUTES)
            return copy(dailyMinutes = days[0], dailyByWeekday = days)
        }

        /** A quarter of an hour, 0 = no limit. */
        fun withSession(delta: Int): Limits =
            copy(sessionMinutes = stepped(sessionMinutes, delta, 15, 0, MAX_SESSION_MINUTES))

        /** A quarter of an hour per press, down to 0 — "answering questions earns nothing". */
        fun withQuizAward(delta: Int): Limits =
            copy(quizAwardMinutes = stepped(quizAwardMinutes, delta, 15, 0, MAX_AWARD_MINUTES))

        /** A quarter of an hour per press, down to 0 — no ceiling, which is the same as off. */
        fun withQuizAwardDay(delta: Int): Limits =
            copy(quizAwardDailyMinutes = stepped(quizAwardDailyMinutes, delta, 15, 0, MAX_AWARD_DAILY_MINUTES))

        /** Ten minutes, never 0: with no session limit there is nothing for the interval to follow. */
        fun withInterval(delta: Int): Limits =
            copy(intervalMinutes = stepped(intervalMinutes, delta, 10, INTERVAL_MIN_MINUTES, MAX_INTERVAL_MINUTES))

        private fun stepped(value: Int, delta: Int, unit: Int, min: Int, max: Int): Int {
            val stops = (max - min) / unit
            return min + ((value - min) / unit + delta).coerceIn(0, stops) * unit
        }
    }

    /**
     * The counters, as they stood when they were last written. [day] is the local date they belong
     * to; a different date on load means they are yesterday's and go.
     */
    data class Progress(
        val day: String,
        /** The daily budget this day was saved with, so a change made while the TV was off is seen. */
        val dayBudgetMs: Long = 0L,
        val dailyUsedMs: Long = 0L,
        val dailyExtraMs: Long = 0L,
        /**
         * The pre-2026-12-07 Boolean, kept so a state written by an older build still reads and a
         * printed state still hands back: true means "a window to the end of the day". Nothing new
         * writes it — [unrestrictedUntilWallMs] is the truth — and both are filled on read so a
         * round trip keeps its meaning.
         */
        val unrestricted: Boolean = false,
        val sessionUsedMs: Long = 0L,
        val state: WatchTimer.State = WatchTimer.State.Normal,
        /** Wall-clock time the countdown ends, or 0 when none is running. */
        val intervalEndsWallMs: Long = 0L,
        /** The settings change that pardoned this day (改额度不追溯); counted, just not locked. */
        val dailyPardoned: Boolean = false,
        /** Wall-clock time the parent window closes; 0 = none open (2026-12-07, was [unrestricted]). */
        val unrestrictedUntilWallMs: Long = 0L,
    )

    /**
     * The three settings. The seven daily budgets are read as a group: the day keys are written
     * together, so a half-written set cannot happen. A television that has never had them gets
     * [DEFAULT_DAILY_BY_WEEKDAY]; one that had a single daily value keeps it on all seven days —
     * a family that had set 45 minutes did not ask for weekdays to open up.
     */
    fun limits(): Limits {
        val stored = (1..WEEK_DAYS).map { prefs.getInt(dayKeyOf(it), UNSET) }
        val daily = if (stored.all { it == UNSET }) {
            val legacy = prefs.getInt(KEY_DAILY, UNSET)
            when {
                legacy == UNSET -> DEFAULT_DAILY_BY_WEEKDAY
                legacy > 0 -> List(WEEK_DAYS) { legacy }
                else -> DEFAULT_DAILY_BY_WEEKDAY
            }
        } else {
            stored.map { if (it == UNSET) 0 else it }
        }
        return Limits(
            dailyMinutes = daily[0],
            sessionMinutes = prefs.getInt(KEY_SESSION, 0),
            intervalMinutes = prefs.getInt(KEY_INTERVAL, INTERVAL_MIN_MINUTES),
            dailyByWeekday = daily,
            quizAwardMinutes = prefs.getInt(KEY_AWARD, DEFAULT_AWARD_MINUTES),
            quizAwardDailyMinutes = prefs.getInt(KEY_AWARD_DAY, DEFAULT_AWARD_DAILY_MINUTES),
        ).clamped()
    }

    fun saveLimits(limits: Limits) {
        val fit = limits.clamped()
        prefs.edit {
            // Monday's value stays in the old key: it is what an older server and the acceptance
            // script read, and the wire protocol keeps sending it.
            putInt(KEY_DAILY, fit.dailyMinutes)
            for (weekday in 1..WEEK_DAYS) putInt(dayKeyOf(weekday), fit.dailyByWeekday[weekday - 1])
            putInt(KEY_SESSION, fit.sessionMinutes)
            putInt(KEY_INTERVAL, fit.intervalMinutes)
            putInt(KEY_AWARD, fit.quizAwardMinutes)
            putInt(KEY_AWARD_DAY, fit.quizAwardDailyMinutes)
        }
    }

    /** Null until something has been written: the first start has no counters at all. */
    fun progress(nowWall: Long = System.currentTimeMillis()): Progress? {
        val day = prefs.getString(KEY_DAY, null) ?: return null
        return Progress(
            day = day,
            dayBudgetMs = prefs.getLong(KEY_DAY_BUDGET, 0L),
            dailyUsedMs = prefs.getLong(KEY_DAILY_USED, 0L),
            dailyExtraMs = prefs.getLong(KEY_DAILY_EXTRA, 0L),
            // A build before 2026-12-07 wrote only this Boolean. It is still read, and [Parental]
            // reads it as what it always meant — a window to the end of the day; the deadline
            // beside it wins when both are there.
            unrestricted = prefs.getBoolean(KEY_UNRESTRICTED, false),
            sessionUsedMs = prefs.getLong(KEY_SESSION_USED, 0L),
            state = WatchTimer.State.entries.firstOrNull { it.name == prefs.getString(KEY_STATE, null) }
                ?: WatchTimer.State.Normal,
            intervalEndsWallMs = prefs.getLong(KEY_INTERVAL_ENDS, 0L),
            unrestrictedUntilWallMs = prefs.getLong(KEY_UNRESTRICTED_UNTIL, 0L),
        )
    }

    fun saveProgress(p: Progress) {
        prefs.edit {
            putString(KEY_DAY, p.day)
            putLong(KEY_DAY_BUDGET, p.dayBudgetMs)
            putLong(KEY_DAILY_USED, p.dailyUsedMs)
            putLong(KEY_DAILY_EXTRA, p.dailyExtraMs)
            putBoolean(KEY_UNRESTRICTED, p.unrestricted)
            putLong(KEY_UNRESTRICTED_UNTIL, p.unrestrictedUntilWallMs)
            putLong(KEY_SESSION_USED, p.sessionUsedMs)
            putString(KEY_STATE, p.state.name)
            putLong(KEY_INTERVAL_ENDS, p.intervalEndsWallMs)
        }
    }

    fun clearProgress() {
        prefs.edit {
            remove(KEY_DAY)
            remove(KEY_DAY_BUDGET)
            remove(KEY_DAILY_USED)
            remove(KEY_DAILY_EXTRA)
            remove(KEY_UNRESTRICTED)
            remove(KEY_UNRESTRICTED_UNTIL)
            remove(KEY_SESSION_USED)
            remove(KEY_STATE)
            remove(KEY_INTERVAL_ENDS)
        }
    }

    // ---- the password ----

    fun hasPin(): Boolean = !prefs.getString(KEY_PIN, null).isNullOrEmpty()

    /** Only ever called with a password the pad has already checked for length. */
    fun setPin(pin: String) {
        prefs.edit { putString(KEY_PIN, digest(PIN_SCOPE, pin)) }
    }

    fun clearPin() {
        prefs.edit { remove(KEY_PIN) }
    }

    fun verifyPin(pin: String): Boolean {
        val stored = prefs.getString(KEY_PIN, null) ?: return false
        return same(stored, digest(PIN_SCOPE, pin))
    }

    /**
     * The fixed administrator phrase, which is the way back in when the password is forgotten
     * (spec, 忘记密码). Only its hash is here: the phrase itself is not in the APK's strings, and
     * the hash of a documented phrase is a lock on the front door rather than a secret. A build
     * injected from local/admin.properties (gitignored); see AGENTS.md.
     */
    fun verifyAdmin(phrase: String): Boolean =
        ADMIN_HASH.isNotEmpty() && same(ADMIN_HASH, digest(ADMIN_SCOPE, phrase))

    companion object {
        /** 12 hours: the top of the daily stepper. */
        const val MAX_DAILY_MINUTES = 12 * 60

        /** An hour for one passed group: more than that is not a group of five questions. */
        const val MAX_AWARD_MINUTES = 60

        /** Three hours a day, the same ceiling the phone page offers. */
        const val MAX_AWARD_DAILY_MINUTES = 180

        /** Three groups a day is the hard cap whatever the settings say (server: MAX_SUCCESS_PER_DAY). */
        const val MAX_SUCCESS_PER_DAY = 3

        /** Monday to Sunday, ISO order: the shape of [Limits.dailyByWeekday]. */
        const val WEEK_DAYS = 7

        /** ISO weekday of Monday, which is [Limits.dailyMinutes]. */
        const val MONDAY = 1

        /**
         * What a television with no seven-day setting starts from (2026-12-06, the owner's choice):
         * Monday to Thursday unlimited, Friday to Sunday one hour. A home that already had a single
         * daily value keeps it on every day instead — see [limits].
         */
        val DEFAULT_DAILY_BY_WEEKDAY = listOf(0, 0, 0, 0, 60, 60, 60)

        /** 0-based index into [Limits.dailyByWeekday] for an ISO weekday (1 = Monday). */
        fun dayIndex(weekday: Int): Int = (weekday - 1).coerceIn(0, WEEK_DAYS - 1)

        /** The ISO weekday a [dayKey] falls on. Monday when the key cannot be read. */
        fun weekdayOf(dayKey: String): Int =
            runCatching { java.time.LocalDate.parse(dayKey).dayOfWeek.value }.getOrDefault(MONDAY)

        private fun dayKeyOf(weekday: Int): String = "${KEY_DAILY}_$weekday"

        /** The household's own numbers, from before they were a setting (limits.py: AWARD_MS, 90 min). */
        const val DEFAULT_AWARD_MINUTES = 30
        const val DEFAULT_AWARD_DAILY_MINUTES = 90

        /** What a key that was never written reads as: below every legal value. */
        private const val UNSET = -1

        /** The daily top in whole hours: 12, what the hour half of the panel's stepper stops at. */
        private const val MAX_HOURS = MAX_DAILY_MINUTES / 60

        /**
         * What the minutes half of the day's row can hold, in the order a press walks through it:
         * the quarter-hours, and inside the first hour a stop at 1 minute as well — short enough
         * to reach the lock screen in a minute, which is how 「去做题，换时长」 gets verified.
         * Above the first hour the stop is gone, and at twelve hours there is no room left at all.
         */
        private val DAILY_MINUTES_FIRST_HOUR = intArrayOf(0, 1, 15, 30, 45)
        private val DAILY_MINUTES_LATER = intArrayOf(0, 15, 30, 45)
        private val DAILY_MINUTES_AT_THE_TOP = intArrayOf(0)

        /** 60 minutes: the top of the session stepper. */
        const val MAX_SESSION_MINUTES = 60

        /** 10 minutes: the shortest interval, and the only value when the session limit is off. */
        const val INTERVAL_MIN_MINUTES = 10

        const val MAX_INTERVAL_MINUTES = 60

        private const val PREFS = "parental"
        private const val KEY_DAILY = "daily_minutes"
        private const val KEY_SESSION = "session_minutes"
        private const val KEY_INTERVAL = "interval_minutes"
        private const val KEY_AWARD = "quiz_award_minutes"
        private const val KEY_AWARD_DAY = "quiz_award_daily_minutes"
        private const val KEY_DAY = "day"
        private const val KEY_DAY_BUDGET = "day_budget_ms"
        private const val KEY_DAILY_USED = "daily_used_ms"
        private const val KEY_DAILY_EXTRA = "daily_extra_ms"
        private const val KEY_UNRESTRICTED = "daily_unrestricted"
        private const val KEY_UNRESTRICTED_UNTIL = "daily_unrestricted_until"
        private const val KEY_SESSION_USED = "session_used_ms"
        private const val KEY_STATE = "state"
        private const val KEY_INTERVAL_ENDS = "interval_ends_wall"
        private const val KEY_PIN = "pin_hash"
        private const val KEY_STRICT = "strict_watch"
        private const val KEY_TICKET = "ticket_minutes"

        private const val PIN_SCOPE = "aerial-parental:"
        private const val ADMIN_SCOPE = "aerial-admin:"

        /**
         * Hash of the administrator recovery phrase, injected at build time from
         * local/admin.properties (gitignored, see AGENTS.md). A checkout without
         * that file gets an empty string, which disables the recovery path.
         */
        private val ADMIN_HASH: String get() = BuildConfig.ADMIN_HASH

        /**
         * The hour the day turns over: four in the morning, not midnight (docs/PARENTAL.md,
         * 做题换时长). A film that starts at half past eleven is not cut in two by the date, and a
         * child who watched until midnight does not wake up to a fresh budget while the parents are
         * asleep. Everything that counts a day uses this — the three limits, the quiz's awards and
         * the tickets that carry them — so there is one roll-over moment on the television.
         */
        const val DAY_ROLLOVER_HOUR = 4

        /**
         * The local date [millis] falls on, which is how a day is told from the next.
         *
         * The four hours come off the **civil** time: [java.time.LocalDateTime] arithmetic, not
         * [java.time.ZonedDateTime.minusHours], which subtracts from the instant and would turn the
         * day over at five o'clock for the half of the year that is on summer time. The date is all
         * that is wanted, so a zone where four in the morning does not exist needs no special case.
         */
        fun dayKey(millis: Long, zone: ZoneId = ZoneId.systemDefault()): String =
            Instant.ofEpochMilli(millis).atZone(zone).toLocalDateTime()
                .minusHours(DAY_ROLLOVER_HOUR.toLong()).toLocalDate().toString()

        /**
         * When the accounting day containing [millis] ends: the next local 04:00, as wall-clock.
         * Built from a local date and hours rather than by subtracting from an instant, so the
         * half-year with daylight saving does not move the boundary (same reason as [dayKey]).
         */
        fun dayEndWall(millis: Long, zone: ZoneId = ZoneId.systemDefault()): Long {
            val local = Instant.ofEpochMilli(millis).atZone(zone).toLocalDateTime()
            val cutoff = local.toLocalDate().atStartOfDay().plusHours(DAY_ROLLOVER_HOUR.toLong())
            val end = if (local < cutoff) cutoff else cutoff.plusDays(1)
            return end.atZone(zone).toInstant().toEpochMilli()
        }

        // ---- 严格模式 (docs/PARENTAL.md, 严格模式) ----

        /** A ticket's length in the choices the settings page offers. */
        val TICKET_CHOICES = listOf(15, 30, 45, 60)

        const val DEFAULT_TICKET_MINUTES = 30

        /**
         * Whether a video app needs a ticket too. Off by default: 记账 is what most homes want, and
         * this mode costs a parent being there — see the spec for what each one can and cannot do.
         */
        fun strictWatch(context: Context): Boolean = store(context).getBoolean(KEY_STRICT, false)

        /** Switching the mode off ends any ticket at once: nothing may outlive the mode it was for. */
        fun setStrictWatch(context: Context, on: Boolean) {
            store(context).edit { putBoolean(KEY_STRICT, on) }
            if (!on) WatchTicket.clear()
        }

        /** How long one ticket lasts; one of [TICKET_CHOICES]. */
        fun ticketMinutes(context: Context): Int =
            store(context).getInt(KEY_TICKET, DEFAULT_TICKET_MINUTES)
                .takeIf { it in TICKET_CHOICES } ?: DEFAULT_TICKET_MINUTES

        fun setTicketMinutes(context: Context, minutes: Int) {
            store(context).edit { putInt(KEY_TICKET, minutes.coerceIn(TICKET_CHOICES.first(), TICKET_CHOICES.last())) }
        }

        private fun store(context: Context) =
            context.applicationContext.getSharedPreferences(PREFS, Context.MODE_PRIVATE)

        private fun digest(scope: String, text: String): String {
            val bytes = MessageDigest.getInstance("SHA-256").digest((scope + text).toByteArray(Charsets.UTF_8))
            return buildString(bytes.size * 2) {
                for (b in bytes) {
                    val v = b.toInt() and 0xFF
                    append(HEX[v ushr 4])
                    append(HEX[v and 0x0F])
                }
            }
        }

        private const val HEX = "0123456789abcdef"

        /** Compared as bytes so that a wrong guess takes the same time however wrong it is. */
        private fun same(a: String, b: String): Boolean =
            MessageDigest.isEqual(a.toByteArray(Charsets.UTF_8), b.toByteArray(Charsets.UTF_8))
    }
}
