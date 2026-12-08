package app.orchard.tv.parental

import app.orchard.tv.parental.ParentalStore.Limits
import app.orchard.tv.parental.ParentalStore.Companion.DAILY_STEP_MINUTES
import app.orchard.tv.parental.ParentalStore.Companion.NO_LIMIT_MINUTES
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The settings page's steppers, which are the part of the parental module with the awkward
 * corners: since 2026-12-08 the day's 0 means 不可看 rather than 不限, 720 means 不限, and the two
 * ends wrap into each other; the interval still has no 0 at all. Kept in [Limits] so they can be
 * checked without a screen.
 */
class LimitsTest {

    private fun daily(minutes: Int) = Limits(dailyMinutes = minutes)

    // ---- the day, half an hour at a time ----

    @Test
    fun theStepIsHalfAnHour() {
        assertEquals(30, DAILY_STEP_MINUTES)
        assertEquals(30, daily(0).withDailyStep(1).dailyMinutes)
        assertEquals(60, daily(30).withDailyStep(1).dailyMinutes)
        // 690 is the last stop before 不限: one more press lands on 720 rather than 720 + 30.
        assertEquals(NO_LIMIT_MINUTES, daily(690).withDailyStep(1).dailyMinutes)
    }

    @Test
    fun noWatchingStepsRightIntoHalfAnHour() {
        // 0 is 不可看 now, so → has to leave it: a day the parent just took away must be fixable
        // with one press rather than a run through every number up to the top.
        assertEquals(30, daily(0).withDailyStep(1).dailyMinutes)
    }

    @Test
    fun noWatchingStepsLeftStraightToUnlimited() {
        // The two things a parent most often wants — the day taken away, the day with no ceiling —
        // are one press apart in each direction.
        assertEquals(NO_LIMIT_MINUTES, daily(0).withDailyStep(-1).dailyMinutes)
        assertEquals(720, daily(0).withDailyStep(-1).dailyMinutes)
    }

    @Test
    fun unlimitedStepsRightBackToNoWatching() {
        assertEquals(0, daily(NO_LIMIT_MINUTES).withDailyStep(1).dailyMinutes)
    }

    @Test
    fun unlimitedStepsDownToHalfAnHourShortOfIt() {
        assertEquals(690, daily(NO_LIMIT_MINUTES).withDailyStep(-1).dailyMinutes)
    }

    @Test
    fun theStepNeverLeavesTheRange() {
        for (minutes in 0..NO_LIMIT_MINUTES step 30) {
            for (delta in listOf(-1, 1)) {
                val next = daily(minutes).withDailyStep(delta).dailyMinutes
                assertEquals(true, next in 0..NO_LIMIT_MINUTES)
                // Everything the panel can produce is on the half hour, so the value it shows is
                // the value the store keeps.
                assertEquals(0, next % DAILY_STEP_MINUTES)
            }
        }
    }

    @Test
    fun anOddValueJustStepsFromWhereItIs() {
        // A number that is not on the half hour can only come from an older build or the phone page
        // writing straight through. The press is a step, not a snap, so 45 becomes 75 or 15 — the
        // panel then shows a value it can keep stepping from either way.
        assertEquals(75, daily(45).withDailyStep(1).dailyMinutes)
        assertEquals(15, daily(45).withDailyStep(-1).dailyMinutes)
    }

    @Test
    fun aPressOfNothingChangesNothing() {
        val l = Limits(dailyMinutes = 90, sessionMinutes = 30, intervalMinutes = 20)
        assertEquals(l, l.withDailyStep(0))
        assertEquals(l, l.withSession(0))
        assertEquals(l, l.withInterval(0))
        assertEquals(l, l.withQuizAward(0))
        assertEquals(l, l.withQuizAwardDay(0))
    }

    // ---- 答题加时, half an hour a press too ----

    @Test
    fun theAwardStepsHalfAnHourAtATime() {
        assertEquals(30, Limits(quizAwardMinutes = 0).withQuizAward(1).quizAwardMinutes)
        assertEquals(60, Limits(quizAwardMinutes = 30).withQuizAward(1).quizAwardMinutes)
        assertEquals(30, Limits(quizAwardMinutes = 60).withQuizAward(-1).quizAwardMinutes)
        assertEquals(0, Limits(quizAwardMinutes = 30).withQuizAward(-1).quizAwardMinutes)
        // 0 is "answering questions earns nothing", and it is the bottom stop rather than wrapping.
        assertEquals(0, Limits(quizAwardMinutes = 0).withQuizAward(-1).quizAwardMinutes)
        assertEquals(60, Limits(quizAwardMinutes = 60).withQuizAward(1).quizAwardMinutes)
    }

    @Test
    fun theAwardCeilingStepsHalfAnHourAtATime() {
        assertEquals(120, Limits(quizAwardDailyMinutes = 90).withQuizAwardDay(1).quizAwardDailyMinutes)
        assertEquals(60, Limits(quizAwardDailyMinutes = 90).withQuizAwardDay(-1).quizAwardDailyMinutes)
        assertEquals(0, Limits(quizAwardDailyMinutes = 30).withQuizAwardDay(-1).quizAwardDailyMinutes)
        assertEquals(180, Limits(quizAwardDailyMinutes = 180).withQuizAwardDay(1).quizAwardDailyMinutes)
    }

    @Test
    fun howManyGroupsADayPaysFor() {
        // Three at most, and the ceiling can cut that short: 90 minutes at 30 a group is three.
        assertEquals(3, Limits(quizAwardMinutes = 30, quizAwardDailyMinutes = 90).awardGroups)
        assertEquals(2, Limits(quizAwardMinutes = 30, quizAwardDailyMinutes = 60).awardGroups)
        assertEquals(1, Limits(quizAwardMinutes = 30, quizAwardDailyMinutes = 30).awardGroups)
        assertEquals(0, Limits(quizAwardMinutes = 0, quizAwardDailyMinutes = 90).awardGroups)
        assertEquals(0, Limits(quizAwardMinutes = 30, quizAwardDailyMinutes = 0).awardGroups)
    }

    // ---- the session and the interval ----

    @Test
    fun theSessionStepsByAQuarterOfAnHour() {
        assertEquals(15, Limits(sessionMinutes = 0).withSession(1).sessionMinutes)
        assertEquals(30, Limits(sessionMinutes = 45).withSession(-1).sessionMinutes)
        assertEquals(60, Limits(sessionMinutes = 45).withSession(1).sessionMinutes)
        assertEquals(60, Limits(sessionMinutes = 60).withSession(1).sessionMinutes)
        // 0 still means 不限 for the session; only the day changed meaning (2026-12-08).
        assertEquals(0, Limits(sessionMinutes = 15).withSession(-1).sessionMinutes)
    }

    @Test
    fun theIntervalStepsByTenMinutesAndHasNoZero() {
        assertEquals(10, Limits(intervalMinutes = 10).withInterval(-1).intervalMinutes)
        assertEquals(20, Limits(intervalMinutes = 10).withInterval(1).intervalMinutes)
        assertEquals(60, Limits(intervalMinutes = 50).withInterval(1).intervalMinutes)
        assertEquals(60, Limits(intervalMinutes = 60).withInterval(1).intervalMinutes)
    }

    @Test
    fun whatTheSteppersProduceIsAlreadyInRange() {
        val pressed = daily(660)
            .withDailyStep(1)
            .withSession(9)
            .withInterval(9)
            .withQuizAward(9)
            .withQuizAwardDay(9)
        assertEquals(pressed, pressed.clamped())
    }

    // ---- seven days (docs/PARENTAL.md, 按周设置) ----

    @Test
    fun eachDayStepsOnItsOwn() {
        val week = Limits(dailyByWeekday = List(7) { 0 })
        val friday = week.withDailyStep(1, weekday = 5)
        assertEquals(30, friday.dailyMinutesFor(5))
        assertEquals(0, friday.dailyMinutesFor(4))
        assertEquals(0, friday.dailyMinutesFor(6))
        // Monday is still what the old single value reads, and it did not move.
        assertEquals(0, friday.dailyMinutes)
    }

    @Test
    fun mondayIsTheMirrorOfTheFirstEntry() {
        val week = Limits(dailyByWeekday = listOf(0, 30, 30, 30, 60, 60, 60))
        assertEquals(0, week.dailyMinutes)
        val longer = week.withDailyStep(1, weekday = 1)
        assertEquals(longer.dailyByWeekday[0], longer.dailyMinutes)
        assertEquals(30, longer.dailyMinutes)
    }

    @Test
    fun theDaysWrapIntoEachOtherToo() {
        // Sunday and Friday are the two days the default week leaves at 0; ← there is 不限 for that
        // day alone, and → at 不限 takes that day away again.
        val week = Limits(dailyByWeekday = List(7) { 0 })
        assertEquals(NO_LIMIT_MINUTES, week.withDailyStep(-1, weekday = 6).dailyMinutesFor(6))
        assertEquals(NO_LIMIT_MINUTES, week.withDailyStep(-1, weekday = 5).dailyMinutesFor(5))
        val open = week.withEveryDay(NO_LIMIT_MINUTES)
        assertEquals(0, open.withDailyStep(1, weekday = 5).dailyMinutesFor(5))
        assertEquals(NO_LIMIT_MINUTES, open.withDailyStep(1, weekday = 5).dailyMinutesFor(6))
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
        // A protocol bug must not crash the clock: missing days become 不限, which is what an
        // unwritten day has always meant here.
        val odd = Limits(dailyByWeekday = listOf(30, 45)).clamped()
        assertEquals(7, odd.dailyByWeekday.size)
        assertEquals(listOf(30, 45, 720, 720, 720, 720, 720), odd.dailyByWeekday)
    }

    @Test
    fun everyDayIsClampedOnItsOwn() {
        val wild = Limits(dailyByWeekday = listOf(-5, 0, 30, 720, 9999, 60, 15)).clamped()
        assertEquals(listOf(0, 0, 30, 720, 720, 60, 15), wild.dailyByWeekday)
    }
}
