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
            dailyByWeekday = normalisedDays().map { it.coerceIn(0, NO_LIMIT_MINUTES) },
            quizAwardMinutes = quizAwardMinutes.coerceIn(0, MAX_AWARD_MINUTES),
            quizAwardDailyMinutes = quizAwardDailyMinutes.coerceIn(0, MAX_AWARD_DAILY_MINUTES),
        ).let { it.copy(dailyMinutes = it.dailyByWeekday[0]) }

        /** Seven entries whatever was handed in: a short list would index out of bounds later. */
        private fun normalisedDays(): List<Int> =
            if (dailyByWeekday.size == WEEK_DAYS) dailyByWeekday
            else List(WEEK_DAYS) { dailyByWeekday.getOrElse(it) { NO_LIMIT_MINUTES } }

        // ---- what one press of ← or → does on the settings page ----
        //
        // These are here rather than in the panel because they are the part with the awkward
        // corners (0 means "no limit", the day's top is 12 hours, the interval has no 0) and they
        // can be read and tested without a screen.

        /**
         * Half an hour either way for one day of the week (ISO: 1 = Monday), and the two ends wrap
         * into each other (2026-12-08): ← at 0 — 不可看 — lands on [NO_LIMIT_MINUTES], and → there
         * lands back on 0. The day the parent took away and the day with no ceiling are the two
         * things a parent most often wants, so each is one press from the other rather than a run
         * of presses through every number in between.
         *
         * The hours-and-minutes pair this replaced was two controls to reach a number the phone
         * page sets in one, and the 15-minute stops made 45 and 90 several presses apart.
         */
        fun withDailyStep(delta: Int, weekday: Int = MONDAY): Limits {
            if (delta == 0) return this
            return withDay(weekday, steppedDaily(dailyMinutesFor(weekday), delta))
        }

        /** The same budget for all seven days, for a page that offers one number (the probe, tests). */
        fun withEveryDay(minutes: Int): Limits {
            val each = minutes.coerceIn(0, NO_LIMIT_MINUTES)
            return copy(dailyMinutes = each, dailyByWeekday = List(WEEK_DAYS) { each })
        }

        private fun steppedDaily(minutes: Int, delta: Int): Int = when {
            delta > 0 && minutes >= NO_LIMIT_MINUTES -> 0
            delta < 0 && minutes <= 0 -> NO_LIMIT_MINUTES
            else -> (minutes + delta * DAILY_STEP_MINUTES).coerceIn(0, NO_LIMIT_MINUTES)
        }

        /** One day set outright, for a control that works out the new value itself. */
        fun withDaily(weekday: Int, minutes: Int): Limits = withDay(weekday, minutes)

        /** One day rewritten, with [dailyMinutes] carried along so the two cannot disagree. */
        private fun withDay(weekday: Int, minutes: Int): Limits {
            val days = normalisedDays().toMutableList()
            days[dayIndex(weekday)] = minutes.coerceIn(0, NO_LIMIT_MINUTES)
            return copy(dailyMinutes = days[0], dailyByWeekday = days)
        }

        /** A quarter of an hour, 0 = no limit. */
        fun withSession(delta: Int): Limits =
            copy(sessionMinutes = stepped(sessionMinutes, delta, 15, 0, MAX_SESSION_MINUTES))

        /** Half an hour per press since 2026-12-08, down to 0 — "answering questions earns nothing". */
        fun withQuizAward(delta: Int): Limits =
            copy(quizAwardMinutes = stepped(quizAwardMinutes, delta, 30, 0, MAX_AWARD_MINUTES))

        /** Half an hour per press, down to 0 — no ceiling, which is the same as off. */
        fun withQuizAwardDay(delta: Int): Limits =
            copy(quizAwardDailyMinutes = stepped(quizAwardDailyMinutes, delta, 30, 0, MAX_AWARD_DAILY_MINUTES))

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
                // A single value from before the week was separate. 0 there meant 不限, which is
                // NO_LIMIT_MINUTES since 2026-12-08; reading it as 不可看 would lock the television
                // on the first start after the update.
                legacy > 0 -> List(WEEK_DAYS) { legacy }
                else -> List(WEEK_DAYS) { NO_LIMIT_MINUTES }
            }
        } else {
            migratedDays(stored)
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

    /**
     * The seven stored days read under the 2026-12-08 meaning, rewriting the old 0s once.
     *
     * Until this build 0 was 不限; from it, 0 is 不可看. The numbers did not change, their meaning
     * did, and a stored set has no way to say which reading it was written under — so the first read
     * after the update turns every 0/UNSET into [Limits.NO_LIMIT_MINUTES] and records that it did.
     * A household that genuinely wants a day with no watching sets it afterwards; the two meanings
     * are one press apart on the panel.
     */
    private fun migratedDays(stored: List<Int>): List<Int> {
        val days = stored.map { if (it == UNSET) NO_LIMIT_MINUTES else it }
        if (prefs.getBoolean(KEY_DAILY_SEMANTICS, false)) return days
        val fixed = days.map { if (it <= 0) NO_LIMIT_MINUTES else it }
        prefs.edit {
            putBoolean(KEY_DAILY_SEMANTICS, true)
            for (weekday in 1..WEEK_DAYS) putInt(dayKeyOf(weekday), fixed[weekday - 1])
            putInt(KEY_DAILY, fixed[0])
        }
        return fixed
    }

    fun saveLimits(limits: Limits) {
        val fit = limits.clamped()
        prefs.edit {
            // What is written here is written under the 2026-12-08 meaning, so a 0 the parent set —
            // 不可看 — must not be read back as an old 0 and turned into 720 by [migratedDays].
            putBoolean(KEY_DAILY_SEMANTICS, true)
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
         * The top of the daily stepper, and what 不限 means since 2026-12-08. It is a plain number
         * rather than a sentinel: 0 is now the other end (不可看), and a television that read 0 as
         * "no limit" would lock itself the moment the meaning moved.
         */
        const val NO_LIMIT_MINUTES = MAX_DAILY_MINUTES

        /** What one press of the day's stepper moves by, in minutes (2026-12-08, half hours). */
        const val DAILY_STEP_MINUTES = 30

        /**
         * What a television with no seven-day setting starts from (2026-12-06, the owner's choice):
         * Monday to Thursday unlimited, Friday to Sunday one hour. A home that already had a single
         * daily value keeps it on every day instead — see [limits].
         */
        val DEFAULT_DAILY_BY_WEEKDAY = listOf(
            NO_LIMIT_MINUTES, NO_LIMIT_MINUTES, NO_LIMIT_MINUTES, NO_LIMIT_MINUTES, 60, 60, 60,
        )

        /**
         * Set once the stored days have been read under the 2026-12-08 meaning. Before this flag, a
         * 0 in the store was 不限; after it, 0 is 不可看, so the first start rewrites them — see
         * [limits]. Without it, upgrading would take Monday to Thursday away from a household that
         * had asked for no limit at all.
         */
        private const val KEY_DAILY_SEMANTICS = "daily_semantics_v2"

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
