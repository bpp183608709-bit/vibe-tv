package app.orchard.tv.parental

import app.orchard.tv.parental.ParentalStore.Limits
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The settings page's steppers, which are the part of the parental module with the awkward
 * corners: 0 means "no limit" rather than "zero minutes", the day tops out at 12 hours, and the
 * interval has no 0 at all. Kept in [Limits] so they can be checked without a screen.
 */
class LimitsTest {

    private fun daily(minutes: Int) = Limits(dailyMinutes = minutes)

    // ---- the day, hour half ----

    @Test
    fun outOfUnlimitedRightGivesAQuarterOfAnHour() {
        // Not one hour: 15 minutes would otherwise be three presses away through 1 hour.
        assertEquals(15, daily(0).withDailyHours(1).dailyMinutes)
    }

    @Test
    fun outOfUnlimitedLeftStays() {
        assertEquals(0, daily(0).withDailyHours(-1).dailyMinutes)
    }

    @Test
    fun anHourIsAnHourWhateverTheQuarterIs() {
        assertEquals(45 + 60, daily(45).withDailyHours(1).dailyMinutes)
        assertEquals(90 + 60, daily(90).withDailyHours(1).dailyMinutes)
        assertEquals(90 - 60, daily(90).withDailyHours(-1).dailyMinutes)
    }

    @Test
    fun goingDownToZeroHoursKeepsTheQuarter() {
        assertEquals(30, daily(90).withDailyHours(-1).dailyMinutes)
    }

    @Test
    fun theTwelfthHourDropsTheQuarter() {
        // 11h45m → 12h, not 12h45m: the store would clamp that to 12h behind the panel.
        assertEquals(12 * 60, daily(11 * 60 + 45).withDailyHours(1).dailyMinutes)
    }

    @Test
    fun twelveHoursIsTheTop() {
        assertEquals(12 * 60, daily(12 * 60).withDailyHours(1).dailyMinutes)
    }

    // ---- the day, minute half ----

    @Test
    fun aQuarterOfAnHourEitherWay() {
        assertEquals(60 + 30, daily(60 + 15).withDailyMinutes(1).dailyMinutes)
        assertEquals(60 + 45, daily(60 + 30).withDailyMinutes(1).dailyMinutes)
        assertEquals(60 + 15, daily(60 + 30).withDailyMinutes(-1).dailyMinutes)
    }

    @Test
    fun theQuarterStopsAtItsEnds() {
        assertEquals(45, daily(45).withDailyMinutes(1).dailyMinutes)
        assertEquals(60, daily(60).withDailyMinutes(-1).dailyMinutes)
    }

    @Test
    fun belowTheFirstQuarterSitsAMinute() {
        // 1 minute is the only stop between "no limit" and the first quarter of an hour: with it the
        // daily limit can be reached in a minute, which is how the quiz-for-time door is verified
        // without watching a real quarter of an hour.
        assertEquals(1, daily(15).withDailyMinutes(-1).dailyMinutes)
        assertEquals(15, daily(1).withDailyMinutes(1).dailyMinutes)
        assertEquals(0, daily(1).withDailyMinutes(-1).dailyMinutes)
    }

    @Test
    fun theMinuteDoesNotComeUpIntoTheSecondHour() {
        // 1h1m is a value neither half of the row can produce by stepping, so the hour press drops it.
        assertEquals(60, daily(1).withDailyHours(1).dailyMinutes)
        assertEquals(75, daily(90).withDailyMinutes(-1).dailyMinutes)
    }

    @Test
    fun noQuarterAfterTheTwelfthHour() {
        assertEquals(12 * 60, daily(12 * 60).withDailyMinutes(1).dailyMinutes)
    }

    // ---- the session ----

    @Test
    fun theSessionStepsByAQuarterOfAnHour() {
        assertEquals(15, Limits(sessionMinutes = 0).withSession(1).sessionMinutes)
        assertEquals(30, Limits(sessionMinutes = 45).withSession(-1).sessionMinutes)
        assertEquals(60, Limits(sessionMinutes = 45).withSession(1).sessionMinutes)
        assertEquals(60, Limits(sessionMinutes = 60).withSession(1).sessionMinutes)
    }

    // ---- the interval ----

    @Test
    fun theIntervalStepsByTenMinutesAndHasNoZero() {
        assertEquals(10, Limits(intervalMinutes = 10).withInterval(-1).intervalMinutes)
        assertEquals(20, Limits(intervalMinutes = 10).withInterval(1).intervalMinutes)
        assertEquals(60, Limits(intervalMinutes = 50).withInterval(1).intervalMinutes)
        assertEquals(60, Limits(intervalMinutes = 60).withInterval(1).intervalMinutes)
    }

    @Test
    fun aPressOfNothingChangesNothing() {
        val l = Limits(dailyMinutes = 90, sessionMinutes = 30, intervalMinutes = 20)
        assertEquals(l, l.withDailyHours(0))
        assertEquals(l, l.withDailyMinutes(0))
        assertEquals(l, l.withSession(0))
        assertEquals(l, l.withInterval(0))
    }

    @Test
    fun whatTheSteppersProduceIsAlreadyInRange() {
        val pressed = daily(11 * 60 + 45)
            .withDailyHours(1)
            .withDailyMinutes(1)
            .withSession(9)
            .withInterval(9)
        assertEquals(pressed, pressed.clamped())
    }

    // ---- seven days (docs/PARENTAL.md, 按周设置) ----

    @Test
    fun eachDayStepsOnItsOwn() {
        val week = Limits(dailyByWeekday = List(7) { 0 })
        val friday = week.withDailyHours(1, weekday = 5)
        assertEquals(15, friday.dailyMinutesFor(5))
        assertEquals(0, friday.dailyMinutesFor(4))
        assertEquals(0, friday.dailyMinutesFor(6))
        // Monday is still what the old single value reads, and it did not move.
        assertEquals(0, friday.dailyMinutes)
    }

    @Test
    fun theMinutesHalfStepsOneDayToo() {
        val week = Limits(dailyByWeekday = listOf(60, 60, 60, 60, 60, 60, 60))
        assertEquals(75, week.withDailyMinutes(1, weekday = 7).dailyMinutesFor(7))
        // A whole hour has no quarter below it inside its own hour: the stop is the hour itself.
        assertEquals(60, week.withDailyMinutes(-1, weekday = 2).dailyMinutesFor(2))
        assertEquals(60, week.withDailyMinutes(1, weekday = 2).dailyMinutesFor(1))
    }

    @Test
    fun mondayIsTheMirrorOfTheFirstEntry() {
        val week = Limits(dailyByWeekday = listOf(0, 30, 30, 30, 60, 60, 60))
        assertEquals(0, week.dailyMinutes)
        val longer = week.withDailyHours(1, weekday = 1)
        assertEquals(longer.dailyByWeekday[0], longer.dailyMinutes)
        assertEquals(15, longer.dailyMinutes)
    }

    @Test
    fun everyDayAtOnceIsWhatAnOlderPageSends() {
        // The probe and the phone page's old single row still hand over one number.
        val week = Limits(dailyByWeekday = listOf(0, 0, 0, 0, 60, 60, 60)).withEveryDay(45)
        assertEquals(List(7) { 45 }, week.dailyByWeekday)
        assertEquals(45, week.dailyMinutes)
    }

    @Test
    fun aShortListIsFilledOutRatherThanThrowing() {
        // A protocol bug must not crash the clock: missing days become "no limit".
        val odd = Limits(dailyByWeekday = listOf(30, 45)).clamped()
        assertEquals(7, odd.dailyByWeekday.size)
        assertEquals(listOf(30, 45, 0, 0, 0, 0, 0), odd.dailyByWeekday)
    }

    @Test
    fun everyDayIsClampedOnItsOwn() {
        val wild = Limits(dailyByWeekday = listOf(-5, 0, 30, 720, 9999, 60, 15)).clamped()
        assertEquals(listOf(0, 0, 30, 720, 720, 60, 15), wild.dailyByWeekday)
    }

    @Test
    fun theDaysMoveIndependentlyThroughTheStops() {
        // A day at 0 steps to 15, not to an hour: the same corner as the single-value row.
        val week = Limits(dailyByWeekday = List(7) { 0 })
        assertEquals(15, week.withDailyHours(1, weekday = 6).dailyMinutesFor(6))
        assertEquals(0, week.withDailyHours(-1, weekday = 6).dailyMinutesFor(6))
    }
}
