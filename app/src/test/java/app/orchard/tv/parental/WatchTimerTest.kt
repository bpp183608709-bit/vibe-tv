package app.orchard.tv.parental

import app.orchard.tv.parental.WatchTimer.State
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The table in docs/PARENTAL.md, one case each. Pure logic, so no Robolectric: the tests drive the
 * clock by hand.
 */
class WatchTimerTest {

    private val timer = WatchTimer()
    private var now = 10_000_000L

    /** Minutes in, milliseconds on the timer's clock. */
    private fun mins(value: Int): Long = value * 60_000L

    /**
     * The daily default is 720 — 不限 — because that is what a case that does not mention the day is
     * about; 0 is 不可看 since 2026-12-08 and locks before anything is watched, which the cases that
     * want it ask for by name.
     */
    private fun configure(
        dailyMin: Int = ParentalStore.NO_LIMIT_MINUTES,
        sessionMin: Int = 0,
        intervalMin: Int = 10,
    ) {
        timer.configure(mins(dailyMin), mins(sessionMin), mins(intervalMin), now)
        // Baselines the clock, so the first play() counts from here.
        timer.tick(now, watching = false)
    }

    private fun play(minutes: Int) {
        var left = mins(minutes)
        while (left > 0L) {
            val step = minOf(1_000L, left)
            now += step
            timer.tick(now, watching = true)
            left -= step
        }
    }

    private fun rest(minutes: Int) {
        var left = mins(minutes)
        while (left > 0L) {
            val step = minOf(1_000L, left)
            now += step
            timer.tick(now, watching = false)
            left -= step
        }
    }

    @Test
    fun aBudgetLoweredBelowWhatWasWatchedDoesNotLock() {
        // 6 hours watched under 不限, then the parent sets an hour: the evening is not locked
        // for time that was watched under the old number (2026-12-07).
        configure()
        play(360)
        timer.configure(mins(60), 0, mins(10), now, pardonIfSpent = true)
        assertEquals(State.Normal, timer.state)
        // A pardon is not a window: the clock keeps running, the lock just does not come.
        assertTrue(timer.dailyPardoned)
        assertTrue(!timer.dailyUnrestricted)
    }

    @Test
    fun aBudgetRaisedAboveWhatWasWatchedAppliesAtOnce() {
        configure(dailyMin = 30)
        play(20)
        timer.configure(mins(60), 0, mins(10), now)
        assertEquals(State.Normal, timer.state)
        assertTrue(!timer.dailyPardoned)
    }

    @Test
    fun theDaysOwnFlagSurvivesASettingsWrite() {
        // 今日不限 is about the day, not about the settings: re-applying the same numbers (a restart,
        // a pull from the server) must not turn it back into a lock behind the parent.
        configure(dailyMin = 30)
        play(30)
        assertEquals(State.DailyLimit, timer.state)
        timer.openWindow(now + mins(600), now)
        assertEquals(State.Normal, timer.state)
        timer.configure(mins(30), 0, mins(10), now)
        assertEquals(State.Normal, timer.state)
        assertTrue(timer.dailyUnrestricted)
    }

    @Test
    fun theSwitchTakesTheLimitBack() {
        configure(dailyMin = 30)
        play(30)
        assertEquals(State.DailyLimit, timer.state)
        timer.setDailyUnrestricted(true, now + mins(600), now)
        assertEquals(State.Normal, timer.state)
        timer.setDailyUnrestricted(false, 0L, now)
        assertEquals(State.DailyLimit, timer.state)
        timer.setDailyUnrestricted(true, now + mins(600), now)
        assertEquals(State.Normal, timer.state)
    }

    @Test
    fun aLockAlreadyUpIsNotPardonedByALowerBudget() {
        configure(dailyMin = 30)
        play(30)
        assertEquals(State.DailyLimit, timer.state)
        // Lowering the budget while the screen is locked keeps it locked: the pardon is for a day
        // that was never asked to stop, not a way around a lock that is already up.
        timer.configure(mins(20), 0, mins(10), now)
        assertEquals(State.DailyLimit, timer.state)
    }

    @Test
    fun dailyBudgetAloneLocksTheDay() {
        configure(dailyMin = 120)
        play(119)
        assertEquals(State.Normal, timer.state)
        play(1)
        assertEquals(State.DailyLimit, timer.state)
        assertEquals(mins(120), timer.dailyUsedMs)
    }

    @Test
    fun sessionBudgetGivesTheCountdownThenStartsOver() {
        configure(sessionMin = 30, intervalMin = 10)
        play(30)
        assertEquals(State.Interval, timer.state)
        rest(9)
        assertEquals(State.Interval, timer.state)
        rest(1)
        assertEquals(State.Normal, timer.state)
        assertEquals(0L, timer.sessionUsedMs)
        // The point of the reset: the next 30 minutes are usable again.
        play(29)
        assertEquals(State.Normal, timer.state)
    }

    @Test
    fun theLimitThatRunsOutFirstWins() {
        configure(dailyMin = 20, sessionMin = 30)
        play(20)
        assertEquals(State.DailyLimit, timer.state)
        // No interval: waiting for one would be waiting for nothing.
        assertEquals(0L, timer.intervalEndsAt)
    }

    @Test
    fun bothRunningOutAtOnceGoesToTheDay() {
        configure(dailyMin = 20, sessionMin = 20)
        play(20)
        assertEquals(State.DailyLimit, timer.state)
    }

    @Test
    fun aCountdownKeepsRunningWhenTheBudgetIsLoweredUnderIt() {
        configure(dailyMin = 30, sessionMin = 10)
        play(10)
        assertEquals(State.Interval, timer.state)
        // The settings page lowers the daily budget under what has already been watched. Since
        // 2026-12-07 that pardons the day instead of turning the countdown into a daily lock: the
        // limit that is running here is the session one, and it was not changed.
        timer.configure(mins(5), mins(10), mins(10), now, pardonIfSpent = true)
        assertEquals(State.Interval, timer.state)
        assertTrue(timer.dailyPardoned)
    }

    @Test
    fun extendingAddsToTodayOnly() {
        configure(dailyMin = 20)
        play(20)
        assertEquals(State.DailyLimit, timer.state)
        timer.extendDaily(mins(30), now)
        assertEquals(State.Normal, timer.state)
        play(30)
        assertEquals(State.DailyLimit, timer.state)
        // A new day drops what the password added, not the configured budget.
        timer.rollOver(now)
        assertEquals(State.Normal, timer.state)
        assertEquals(0L, timer.dailyExtraMs)
        play(20)
        assertEquals(State.DailyLimit, timer.state)
    }

    @Test
    fun extendingIntoASpentSessionGivesTheCountdown() {
        configure(dailyMin = 20, sessionMin = 20)
        play(20)
        assertEquals(State.DailyLimit, timer.state)
        timer.extendDaily(mins(30), now)
        // The day has room again, the session does not: the session limit still applies.
        assertEquals(State.Interval, timer.state)
    }

    @Test
    fun aWindowStopsTheClockAndTheSession() {
        // 我看 30 分钟 (2026-12-07): while it is open nothing is counted — not the day, not the
        // session — and the session limit cannot interrupt the parent with an interval.
        configure(dailyMin = 20, sessionMin = 30)
        play(20)
        assertEquals(State.DailyLimit, timer.state)
        val sessionBefore = timer.sessionUsedMs
        timer.openWindow(now + mins(30), now)
        assertEquals(State.Normal, timer.state)
        play(29)
        assertEquals(State.Normal, timer.state)
        assertEquals(mins(20), timer.dailyUsedMs)
        assertEquals(sessionBefore, timer.sessionUsedMs)
    }

    @Test
    fun aWindowAlsoRestsASessionOnlyLimit() {
        // The day has no cap, 30 minutes a session: the lock screen that appears is the interval one,
        // and a parent window has to be able to step out of that too.
        configure(sessionMin = 30)
        play(30)
        assertEquals(State.Interval, timer.state)
        timer.openWindow(now + mins(30), now)
        assertEquals(State.Normal, timer.state)
        play(20)
        assertEquals(State.Normal, timer.state)
        // The window closes on the session that was still used up: the break starts over, now.
        play(11)
        assertEquals(State.Interval, timer.state)
    }

    @Test
    fun aWindowEndsByItselfAndTheDayIsJudgedAgain() {
        configure(dailyMin = 20, sessionMin = 30)
        play(20)
        timer.openWindow(now + mins(30), now)
        play(30)
        // The window closed on the tick that passed its deadline; the day was already spent, so the
        // screen locks again without anyone asking.
        assertEquals(State.DailyLimit, timer.state)
        assertEquals(mins(20), timer.dailyUsedMs)
    }

    @Test
    fun aWindowWithRoomLeftGoesBackToNormal() {
        configure(dailyMin = 60, sessionMin = 0)
        play(10)
        timer.openWindow(now + mins(30), now)
        play(29)
        // Still inside the window: not a second of it was counted.
        assertEquals(mins(10), timer.dailyUsedMs)
        assertEquals(State.Normal, timer.state)
        // The minute that crosses the deadline counts, and the clock runs on from where it was.
        play(2)
        assertEquals(State.Normal, timer.state)
        assertTrue(timer.dailyUsedMs > mins(10))
        var guard = 0
        while (timer.state == State.Normal && guard++ < 120) play(1)
        assertEquals(State.DailyLimit, timer.state)
    }

    @Test
    fun aWindowDoesNotSurviveTheDay() {
        configure(dailyMin = 20)
        play(20)
        timer.openWindow(now + mins(600), now)
        timer.rollOver(now, mins(20))
        assertEquals(State.Normal, timer.state)
        assertTrue(!timer.dailyUnrestricted)
        play(20)
        assertEquals(State.DailyLimit, timer.state)
    }

    @Test
    fun theDayStartedWithoutAWindowStaysWithoutOne() {
        // The window is the parent's statement about *this* evening: a restore that finds its
        // deadline passed must not hand out a free day.
        configure(dailyMin = 20)
        play(20)
        timer.restore(
            WatchTimer.Snapshot(
                dailyUsedMs = mins(20),
                dailyExtraMs = 0L,
                dailyPardoned = false,
                windowUntil = now - 1_000L,
                sessionUsedMs = 0L,
                state = State.Normal,
                intervalEndsAt = 0L,
            ),
            now,
        )
        // What the module does on start: the saved counters, then the settings in force.
        timer.configure(mins(20), 0, mins(10), now)
        assertEquals(State.DailyLimit, timer.state)
        assertTrue(!timer.dailyUnrestricted)
    }

    @Test
    fun skippingTheCountdownStartsTheSessionOver() {
        configure(sessionMin = 30, intervalMin = 30)
        play(30)
        assertEquals(State.Interval, timer.state)
        timer.skipInterval()
        assertEquals(State.Normal, timer.state)
        assertEquals(0L, timer.sessionUsedMs)
        play(10)
        assertEquals(State.Normal, timer.state)
    }

    @Test
    fun anUnlimitedSessionNeverStartsAnInterval() {
        configure(sessionMin = 0, intervalMin = 10)
        play(300)
        assertEquals(State.Normal, timer.state)
    }

    @Test
    fun timeWithoutAVideoIsNotCounted() {
        configure(dailyMin = 60)
        rest(120)
        assertEquals(State.Normal, timer.state)
        assertEquals(0L, timer.dailyUsedMs)
    }

    @Test
    fun aGapTooLongToBeATickIsNotCounted() {
        configure(dailyMin = 120)
        // Five minutes pass in one tick: the process was not running, so only one tick counts.
        now += mins(5)
        timer.tick(now, watching = true)
        assertEquals(WatchTimer.MAX_TICK_MS, timer.dailyUsedMs)
    }

    @Test
    fun fiveQuietMinutesStartANewSession() {
        configure(sessionMin = 30)
        play(20)
        rest(6)
        assertEquals(0L, timer.sessionUsedMs)
        play(10)
        assertEquals(State.Normal, timer.state)
    }

    @Test
    fun aRunningCountdownSurvivesTheNight() {
        configure(sessionMin = 30, intervalMin = 10)
        play(30)
        val deadline = timer.intervalEndsAt
        timer.rollOver(now)
        assertEquals(State.Interval, timer.state)
        assertEquals(deadline, timer.intervalEndsAt)
    }

    @Test
    fun rollOverClearsTheDay() {
        configure(dailyMin = 20)
        play(20)
        assertEquals(State.DailyLimit, timer.state)
        timer.rollOver(now)
        assertEquals(State.Normal, timer.state)
        assertEquals(0L, timer.dailyUsedMs)
        play(15)
        assertEquals(State.Normal, timer.state)
    }

    @Test
    fun aNewDayBringsItsOwnBudget() {
        // Monday: 20 minutes, used up. Tuesday is unlimited (docs/PARENTAL.md, 按周设置).
        configure(dailyMin = 20)
        play(20)
        assertEquals(State.DailyLimit, timer.state)
        timer.rollOver(now, dailyMs = mins(ParentalStore.NO_LIMIT_MINUTES))
        assertEquals(State.Normal, timer.state)
        assertEquals(mins(ParentalStore.NO_LIMIT_MINUTES), timer.dailyBudgetMs)
        play(40)
        assertEquals(State.Normal, timer.state)
    }

    @Test
    fun aNewDayCanAlsoBeShorter() {
        // Monday unlimited, Tuesday half an hour: what was watched today does not follow into it.
        configure()
        play(45)
        assertEquals(State.Normal, timer.state)
        timer.rollOver(now, dailyMs = mins(30))
        assertEquals(State.Normal, timer.state)
        assertEquals(mins(30), timer.dailyBudgetMs)
        assertEquals(0L, timer.dailyUsedMs)
        play(30)
        assertEquals(State.DailyLimit, timer.state)
    }

    @Test
    fun aCountdownRestoredAfterAKillKeepsItsRemainingTime() {
        configure(sessionMin = 30, intervalMin = 30)
        play(30)
        val saved = timer.snapshot()
        val deadline = timer.intervalEndsAt

        val revived = WatchTimer()
        revived.configure(mins(ParentalStore.NO_LIMIT_MINUTES), mins(30), mins(30), now)
        revived.restore(saved, now + mins(10))
        assertEquals(State.Interval, revived.state)
        assertEquals(mins(20), deadline - (now + mins(10)))
    }

    @Test
    fun aCountdownThatRanOutWhileDeadEndsOnRestore() {
        configure(sessionMin = 30, intervalMin = 30)
        play(30)
        val saved = timer.snapshot()

        val revived = WatchTimer()
        revived.configure(mins(ParentalStore.NO_LIMIT_MINUTES), mins(30), mins(30), now)
        revived.restore(saved, now + mins(45))
        assertEquals(State.Normal, revived.state)
        assertEquals(0L, revived.sessionUsedMs)
    }

    @Test
    fun noLimitAnywhereNeverLocks() {
        // 720 is 不限 now, not 0: ten hours in and the day still has room (2026-12-08).
        configure()
        play(600)
        assertEquals(State.Normal, timer.state)
        assertEquals(mins(ParentalStore.NO_LIMIT_MINUTES), timer.dailyBudgetMs)
        assertEquals(0L, timer.sessionBudgetMs)
    }

    @Test
    fun aDayTakenAwayIsNotPardonedTheWayALowerBudgetIs() {
        // 改额度不追溯 pardons a day that was watched under a bigger number. 0 is not a smaller
        // number — it is the parent closing the day — so the screen locks over today's usage.
        configure()
        play(30)
        timer.configure(0L, 0L, mins(10), now, pardonIfSpent = true)
        assertEquals(State.DailyLimit, timer.state)
        assertTrue(!timer.dailyPardoned)
    }

    @Test
    fun aDayTakenAwayLocksBeforeAnythingIsWatched() {
        // 不可看: the screen comes up with nothing watched, and the day's counter stays at zero —
        // waiting behind the lock is not watching.
        configure(dailyMin = 0)
        assertEquals(State.DailyLimit, timer.state)
        play(5)
        assertEquals(0L, timer.dailyUsedMs)
        assertEquals(State.DailyLimit, timer.state)
        // The password still hands out time on such a day: that is the only way to watch at all.
        timer.extendDaily(mins(30), now)
        assertEquals(State.Normal, timer.state)
        play(30)
        assertEquals(State.DailyLimit, timer.state)
        assertEquals(mins(30), timer.dailyUsedMs)
    }

    // ---- the lock screen's clock: checkDeadline, which must move no counter ----

    /** The lock screen's own pass, once a second: the clock, and nothing else. */
    private fun watchTheClock(seconds: Int) {
        repeat(seconds) {
            now += 1_000L
            timer.checkDeadline(now)
        }
    }

    @Test
    fun theLockClockEndsTheCountdownItWasWaitingOn() {
        configure(sessionMin = 30, intervalMin = 10)
        play(30)
        assertEquals(State.Interval, timer.state)
        watchTheClock(9 * 60)
        assertEquals(State.Interval, timer.state)
        // One second short of the deadline is still the lock.
        watchTheClock(59)
        assertEquals(State.Interval, timer.state)
        watchTheClock(1)
        assertEquals(State.Normal, timer.state)
        assertEquals(0L, timer.sessionUsedMs)
        // Waiting is not watching: the day is exactly where the session left it.
        assertEquals(mins(30), timer.dailyUsedMs)
    }

    @Test
    fun theLockClockCountsNothingWhenNothingIsLocked() {
        configure(dailyMin = 120, sessionMin = 30)
        // No tick at all while the clock runs: whatever it does, it cannot add to the counters.
        watchTheClock(20 * 60)
        assertEquals(State.Normal, timer.state)
        assertEquals(0L, timer.dailyUsedMs)
        assertEquals(0L, timer.sessionUsedMs)
    }

    @Test
    fun theLockClockLeavesTheDailyLimitAlone() {
        configure(dailyMin = 30)
        play(30)
        assertEquals(State.DailyLimit, timer.state)
        // However long the screen is up, the day does not come back by itself; only the password
        // or a new day does that.
        watchTheClock(12 * 60 * 60)
        assertEquals(State.DailyLimit, timer.state)
        assertEquals(mins(30), timer.dailyUsedMs)
    }

    @Test
    fun theLockClockDoesNotMoveHomesBaseline() {
        configure(dailyMin = 60)
        // The lock runs between two of Home's passes; the next pass still counts from the last one,
        // so the seconds spent behind the lock are not quietly dropped from a watched minute.
        watchTheClock(10)
        now += 1_000L
        timer.tick(now, watching = true)
        assertEquals(11_000L, timer.dailyUsedMs)
    }
}
