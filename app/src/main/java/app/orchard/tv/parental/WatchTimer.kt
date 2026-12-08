package app.orchard.tv.parental

/**
 * The parental time limits, as a state machine with no Android dependencies: the caller ticks it
 * with elapsedRealtime (and says whether something is playing), and it answers what to show.
 * docs/PARENTAL.md is the spec this implements; change that first.
 *
 * The decisions worth knowing while reading the code:
 *  - The daily and the per-session budgets run at the same time, and whichever runs out first
 *    locks: the daily limit gets its own screen, the session limit gets the countdown.
 *  - A session that runs out when the day has nothing left goes straight to [State.DailyLimit]:
 *    making anyone wait out an interval they cannot use would only annoy them.
 *  - "No limit today" is a **window with a deadline** (2026-12-07): while it is open nothing is
 *    counted and nothing locks, the session limit and its intervals included, and the clock closes
 *    it again by itself. It used to be a flag that kept counting; the parent's evening is no longer
 *    taken out of the child's budget.
 *  - A budget lowered below what was already watched *pardons* the day without stopping the clock:
 *    that is a different thing from the window, so it has its own flag.
 *  - Extending adds to today only: [dailyExtraMs] is kept apart from the configured budget so a
 *    new day starts from the value in the settings.
 *  - [SESSION_GAP_MS] with nothing playing ends the session, so its budget starts over. Pausing
 *    inside a video app counts as nothing playing, which is deliberately lenient: the daily budget
 *    is the hard limit (see the spec's "已知的宽松点").
 */
class WatchTimer {

    enum class State {
        /** Watching is allowed and counted. */
        Normal,

        /** The session budget is used up: locked until the countdown ends or the password skips it. */
        Interval,

        /** Today's budget is used up: locked until the password extends it or lifts it. */
        DailyLimit,
    }

    /** The daily budget as configured, 0 = no limit. */
    private var dailyBaseMs = 0L
    private var sessionBaseMs = 0L
    private var intervalBaseMs = MIN_INTERVAL_MS

    /** What the password added today; cleared at roll-over, unlike the configured budget. */
    var dailyExtraMs = 0L
        private set

    /**
     * 改额度不追溯 (docs/PARENTAL.md): the day is not locked for time watched under a number that has
     * since been lowered, but the time is still counted and the new number takes over tomorrow.
     * Distinct from the window below: a pardon leaves the clock running.
     */
    var dailyPardoned = false
        private set

    /** The parent window's deadline on the caller's clock; 0 = closed. */
    private var windowUntilMs = 0L

    /** The last reading any entry point was given, so [dailyUnrestricted] answers without one. */
    private var nowMs = 0L

    var dailyUsedMs = 0L
        private set
    var sessionUsedMs = 0L
        private set

    var state = State.Normal
        private set

    /** When the countdown ends, on the same clock the caller ticks with; 0 outside [State.Interval]. */
    var intervalEndsAt = 0L
        private set

    /**
     * The parent window is open: nothing is counted and nothing locks (2026-12-07, docs/PARENTAL.md
     * 家长窗口). Named after the flag it replaced, which the settings page and the lock screen still
     * read as "today is not counted against the child".
     */
    val dailyUnrestricted: Boolean get() = windowUntilMs > 0L && nowMs < windowUntilMs

    /** When the window closes, on the caller's clock; 0 when none is open. */
    val windowEndsAt: Long get() = if (dailyUnrestricted) windowUntilMs else 0L

    /** Today's budget including what the password added; 0 means no limit. */
    /**
     * What the day is actually capped at: the setting plus whatever the password or the quiz added.
     * 2026-12-08 dropped the `dailyBaseMs == 0 → 0` short circuit with the meaning of 0: with no base
     * there is still the extra, and a parent who added half an hour to a 不可看 day must get it.
     */
    val dailyBudgetMs: Long get() = dailyBaseMs + dailyExtraMs

    val sessionBudgetMs: Long get() = sessionBaseMs

    val intervalMs: Long get() = intervalBaseMs

    private var lastTickAt = 0L
    private var quietSince = 0L

    /**
     * The three settings, then the state they imply. Called on start and whenever the settings page
     * saves: a changed budget applies to today's usage at once, not from tomorrow (spec, P1-3).
     */
    /**
     * [pardonIfSpent] is for a budget that has just *changed* to below what was already watched
     * (spec, 改额度不追溯): the evening is not locked for time watched under the old number, and
     * the new number takes over from tomorrow. Only the caller knows whether this is a change —
     * [configure] on its own cannot tell a restart with the same settings from a new limit, and
     * pardoning the first would hand out an unlimited day to anyone who restarts the app.
     *
     * A lock that is already up stays up: that one was asked for by the previous number.
     *
     * **A day set to 不可看 is never pardoned** (2026-12-08). The pardon protects time watched under
     * a *bigger* number; 0 is not a smaller number, it is the parent closing the day, and it locks
     * whether or not the child had already watched — including on a day that has not started yet,
     * where `0 >= 0` would otherwise pardon it every time the settings were written.
     */
    fun configure(dailyMs: Long, sessionMs: Long, interval: Long, now: Long, pardonIfSpent: Boolean = false) {
        nowMs = now
        dailyBaseMs = dailyMs.coerceAtLeast(0L)
        sessionBaseMs = sessionMs.coerceAtLeast(0L)
        intervalBaseMs = interval.coerceIn(MIN_INTERVAL_MS, MAX_INTERVAL_MS)
        if (pardonIfSpent && dailyBaseMs > 0L && state != State.DailyLimit && !dailyPardoned &&
            !dailyUnrestricted && dailyUsedMs >= dailyBudgetMs
        ) {
            dailyPardoned = true
        }
        reevaluate(now)
    }

    /** Today's configured budget, as the last [configure] set it; 0 = 不可看 since 2026-12-08. */
    val dailyBase: Long get() = dailyBaseMs

    /**
     * One tick of the caller's clock. [watching] is whether a video is playing (the spec's three
     * signals, already resolved by the caller). Returns the state to show, so the caller can start
     * the lock screen the moment it changes.
     */
    fun tick(now: Long, watching: Boolean): State {
        // A gap longer than MAX_TICK_MS means the process was not running (standby, killed): the
        // time is not known to have been watched, so none of it is counted.
        val dt = if (lastTickAt == 0L) 0L else (now - lastTickAt).coerceIn(0L, MAX_TICK_MS)
        lastTickAt = now
        nowMs = now

        checkDeadline(now)

        if (state == State.Normal) {
            if (!watching) {
                if (quietSince == 0L) quietSince = now
                if (now - quietSince >= SESSION_GAP_MS) sessionUsedMs = 0L
            } else {
                quietSince = 0L
                // An open window counts nothing, for either budget: the parent's evening is not the
                // child's time, and the settings page shows the child's number (2026-12-07).
                if (!dailyUnrestricted) {
                    dailyUsedMs += dt
                    if (sessionBaseMs > 0L) sessionUsedMs += dt
                    reevaluate(now)
                }
            }
        }
        return state
    }

    /** The password's "skip this interval": the session starts over, the day is untouched. */
    fun skipInterval(now: Long = nowMs) {
        if (state == State.Interval) endSession(now)
    }

    /**
     * The countdown as a clock, for a caller that does not count — the lock screen, the guard. An
     * interval whose deadline has passed ends here, so a lock can let go even when Home's own tick is
     * not running (its window destroyed, the app started by the guard after a boot).
     *
     * Deliberately not [tick]: that counts the time between Home's passes, and `lastTickAt` belongs
     * to the one caller that counts. Two tickers a second apart would count every second twice.
     */
    fun checkDeadline(now: Long) {
        nowMs = now
        // The window ends here rather than in tick, for the same reason the countdown does: the
        // lock screen and the guard ask without counting, and a window that closed while Home was
        // not running still has to put the lock back.
        if (windowUntilMs > 0L && now >= windowUntilMs) {
            windowUntilMs = 0L
            reevaluate(now)
            return
        }
        if (state == State.Interval && now >= intervalEndsAt) endSession(now)
    }

    /** The password's 30 minutes / 1 hour / 2 hours: today only, the session limit stays. */
    fun extendDaily(extraMs: Long, now: Long) {
        nowMs = now
        // No `dailyBaseMs == 0` guard (2026-12-08): on a 不可看 day the password is exactly how a
        // parent hands the child specific time, so the extension has to be accepted there.
        dailyExtraMs += extraMs.coerceAtLeast(0L)
        reevaluate(now)
    }

    /**
     * 我看一会儿 / 我看到今晚 (2026-12-07): a deadline on the caller's clock. Until it passes nothing is
     * counted and nothing locks; afterwards the day is judged on the numbers it had before, which
     * [Parental] persists across a restart. Later openings only ever lengthen an open window.
     *
     * A window is always meaningful since 2026-12-08, because a daily budget of 0 is a lock screen
     * rather than the absence of one: the gate that used to skip this for "neither budget" would
     * have made 我看一会儿 do nothing on exactly the day a parent needs it.
     */
    fun openWindow(untilMs: Long, now: Long) {
        nowMs = now
        if (untilMs > windowUntilMs) windowUntilMs = untilMs
        reevaluate(now)
    }

    /**
     * The window put back the way it was found — the settings page's switch. Turning it off with
     * the day already spent locks the screen at once: that is the parent asking for the limit to
     * apply after all.
     */
    fun closeWindow(now: Long) {
        nowMs = now
        if (windowUntilMs == 0L) return
        windowUntilMs = 0L
        reevaluate(now)
    }

    /** [openWindow] and [closeWindow] as one switch, for the settings page and the probes. */
    fun setDailyUnrestricted(on: Boolean, until: Long, now: Long) {
        if (on) openWindow(until, now) else closeWindow(now)
    }

    /**
     * A new local day. Today's usage and extensions go; a running countdown does not, because the
     * wait was already spent (spec, P1-2).
     *
     * [dailyMs] is the new day's budget, because the budget now depends on the weekday
     * (docs/PARENTAL.md, 按周设置). -1 keeps the one in force, which is what a timer without a
     * calendar (a test, the lock screen) passes.
     */
    fun rollOver(now: Long, dailyMs: Long = -1L) {
        dailyUsedMs = 0L
        dailyExtraMs = 0L
        dailyPardoned = false
        // A window is the evening's business, not tomorrow's: 04:00 closes it (docs/PARENTAL.md).
        windowUntilMs = 0L
        if (dailyMs >= 0L) dailyBaseMs = dailyMs
        if (state == State.DailyLimit) {
            state = State.Normal
            reevaluate(now)
        }
    }

    /**
     * What has to survive the process: the counters, the lock, and the window's deadline. The
     * deadline is kept in elapsedRealtime here; ParentalStore stores it as wall-clock instead, since
     * elapsedRealtime restarts at boot.
     */
    data class Snapshot(
        val dailyUsedMs: Long,
        val dailyExtraMs: Long,
        val dailyPardoned: Boolean,
        val windowUntil: Long,
        val sessionUsedMs: Long,
        val state: State,
        val intervalEndsAt: Long,
    )

    fun snapshot() = Snapshot(
        dailyUsedMs,
        dailyExtraMs,
        dailyPardoned,
        if (dailyUnrestricted) windowUntilMs else 0L,
        sessionUsedMs,
        state,
        intervalEndsAt,
    )

    fun restore(s: Snapshot, now: Long) {
        nowMs = now
        dailyUsedMs = s.dailyUsedMs
        dailyExtraMs = s.dailyExtraMs
        dailyPardoned = s.dailyPardoned
        windowUntilMs = s.windowUntil
        sessionUsedMs = s.sessionUsedMs
        state = s.state
        intervalEndsAt = s.intervalEndsAt
        lastTickAt = now
        // A deadline that passed while the process was dead ends now: the countdown, and the window
        // that closed in the meantime.
        if (windowUntilMs > 0L && now >= windowUntilMs) windowUntilMs = 0L
        if (state == State.Interval && now >= intervalEndsAt) endSession(now)
    }

    /** Whichever limit is used up first wins; the daily one wins a tie, so nobody waits for nothing. */
    private fun reevaluate(now: Long) {
        nowMs = now
        // An open window outranks both limits: the parent said "not now", and an interval ending in
        // the middle of their film would only interrupt them. The session counter is left where it
        // was — the parent's time is not counted into it either, and the break starts over when the
        // window closes.
        if (dailyUnrestricted) {
            intervalEndsAt = 0L
            state = State.Normal
            return
        }
        if (state == State.Interval) {
            when {
                dailyExhausted() -> {
                    intervalEndsAt = 0L
                    state = State.DailyLimit
                }
                // The settings page raised or lifted the session budget: no point in waiting now.
                !sessionExhausted() -> endSession(now)
            }
            return
        }
        when {
            dailyExhausted() -> {
                intervalEndsAt = 0L
                state = State.DailyLimit
            }
            sessionExhausted() -> {
                intervalEndsAt = now + intervalBaseMs
                state = State.Interval
            }
            else -> state = State.Normal
        }
    }

    private fun endSession(now: Long) {
        sessionUsedMs = 0L
        intervalEndsAt = 0L
        state = if (dailyExhausted()) State.DailyLimit else State.Normal
        nowMs = now
    }

    /**
     * No `dailyBaseMs > 0` guard since 2026-12-08: 0 is no longer "no limit", it is 不可看 — a day the
     * parent took away — so a budget of zero is spent before it starts. 不限 is a real number now
     * ([ParentalStore.Limits.NO_LIMIT_MINUTES]), which needs no special case here.
     */
    private fun dailyExhausted(): Boolean =
        !dailyPardoned && !dailyUnrestricted && dailyUsedMs >= dailyBudgetMs

    private fun sessionExhausted(): Boolean =
        sessionBaseMs > 0L && sessionUsedMs >= sessionBaseMs

    companion object {
        /** 10 minutes: the shortest interval the settings offer. */
        const val MIN_INTERVAL_MS = 10L * 60_000

        /** 60 minutes: the longest. */
        const val MAX_INTERVAL_MS = 60L * 60_000

        /** A tick longer than this means the process was not running: not counted. */
        const val MAX_TICK_MS = 60_000L

        /** Nothing playing for this long ends the session, so its budget starts over. */
        const val SESSION_GAP_MS = 5L * 60_000
    }
}
