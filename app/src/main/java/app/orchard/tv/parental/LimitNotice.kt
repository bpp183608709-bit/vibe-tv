package app.orchard.tv.parental

import android.content.Context
import android.graphics.Color
import android.graphics.PixelFormat
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.provider.Settings
import android.view.Gravity
import android.view.WindowManager
import android.widget.TextView
import app.orchard.tv.R
import app.orchard.tv.system.DiagLog

/**
 * The word before the lock: five minutes left, then one, shown over whatever is playing.
 *
 * The lock itself is a full-screen activity that arrives without notice, which is correct for the
 * limit but gives no time to finish a scene. The parental clock already counts a second at a time
 * and knows how much is left ([Parental.untilLockMs]); this only says it out loud, in a small plate
 * at the bottom of the screen, over a video app as well as over Aerial.
 *
 * That takes a window of its own — the child is watching someone else's app, so nothing of Aerial's
 * is on screen to draw in. SYSTEM_ALERT_WINDOW is declared for the boot hand-back and granted over
 * ADB by tools/install.sh; without it the notice is skipped (logged) rather than breaking the
 * clock. It never becomes the front window (FLAG_NOT_FOCUSABLE), so the count, the keys and the
 * lock itself carry on untouched.
 *
 * Each warning comes once per run of the budget: it may come again only after the time left has
 * gone back above five minutes (the password's half hour, a new day), never while it counts down.
 */
object LimitNotice {

    private const val TAG = "AerialParental"

    private const val FIVE_MIN_MS = 5 * 60_000L
    private const val ONE_MIN_MS = 60_000L

    /** How long the plate stays before it fades out. */
    private const val SHOW_MS = 7_000L

    /** Time left above five minutes this far that re-arms both warnings. */
    private const val REARM_MS = 20_000L

    private val handler = Handler(Looper.getMainLooper())

    private var plate: TextView? = null
    private var lastLeftMs: Long? = null
    private var warnedFive = false
    private var warnedOne = false

    private val takeDown = Runnable { remove() }

    /**
     * One pass of the parental clock. [leftMs] is what [Parental.untilLockMs] answered: null when
     * nothing is going to run out (locked already, a parent window, no limit).
     */
    fun tick(context: Context, leftMs: Long?) {
        val before = lastLeftMs
        lastLeftMs = leftMs
        if (leftMs == null || leftMs <= 0L) {
            // Locked, or nothing counting: nothing to warn about, and the plate has no business
            // standing over the lock screen.
            warnedFive = false
            warnedOne = false
            remove()
            return
        }
        // Above five minutes again: the budget was extended or a new day started, so both warnings
        // are due again on the way down.
        if (leftMs > FIVE_MIN_MS + REARM_MS) {
            warnedFive = false
            warnedOne = false
            return
        }
        if (before == null) {
            // First pass of this process, already below a threshold: those warnings were due while
            // nothing was ticking, and saying "5 minutes left" with 3 left would be a lie.
            if (leftMs <= FIVE_MIN_MS) warnedFive = true
            if (leftMs <= ONE_MIN_MS) warnedOne = true
            return
        }
        val crossed = { mark: Long -> before > mark && leftMs <= mark }
        when {
            crossed(ONE_MIN_MS) -> {
                warnedFive = true
                warnedOne = true
                show(context, context.getString(R.string.parental_warn_last))
            }
            crossed(FIVE_MIN_MS) -> {
                warnedFive = true
                val minutes = ((leftMs + 59_999L) / 60_000L).coerceAtLeast(1L).toInt()
                show(context, context.getString(R.string.parental_warn_minutes, minutes))
            }
        }
    }

    /** The lock went up, or the process is going away: the plate goes with it. */
    fun clear() {
        lastLeftMs = null
        warnedFive = false
        warnedOne = false
        remove()
    }

    private fun canDraw(context: Context): Boolean =
        if (Build.VERSION.SDK_INT < Build.VERSION_CODES.M) true
        else runCatching { Settings.canDrawOverlays(context) }.getOrDefault(false)

    private fun show(context: Context, text: String) {
        if (!canDraw(context)) {
            // install.sh grants it over ADB; without it the limit still works, only silently.
            DiagLog.i("no overlay permission for the warning before the lock")
            return
        }
        val app = context.applicationContext
        val wm = app.getSystemService(Context.WINDOW_SERVICE) as WindowManager
        val density = app.resources.displayMetrics.density
        fun dp(v: Int) = (v * density).toInt()

        val view = plate?.takeIf { it.isAttachedToWindow } ?: TextView(app).apply {
            setTextColor(Color.WHITE)
            textSize = 21f
            typeface = Typeface.create("sans-serif-medium", Typeface.NORMAL)
            gravity = Gravity.CENTER
            setPadding(dp(30), dp(14), dp(30), dp(14))
            // The same dark glass as Aerial's panels: readable over snow, sky or a bright cartoon.
            background = GradientDrawable().apply {
                cornerRadius = dp(26).toFloat()
                setColor(Color.argb(214, 22, 22, 24))
                setStroke(dp(1), Color.argb(60, 255, 255, 255))
            }
            elevation = dp(8).toFloat()
        }
        view.text = text
        handler.removeCallbacks(takeDown)
        if (!view.isAttachedToWindow) {
            val type = if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O)
                WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY
            else
                @Suppress("DEPRECATION") WindowManager.LayoutParams.TYPE_PHONE
            val params = WindowManager.LayoutParams(
                WindowManager.LayoutParams.WRAP_CONTENT,
                WindowManager.LayoutParams.WRAP_CONTENT,
                type,
                WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE or
                    WindowManager.LayoutParams.FLAG_NOT_TOUCHABLE or
                    WindowManager.LayoutParams.FLAG_LAYOUT_NO_LIMITS,
                PixelFormat.TRANSLUCENT,
            ).apply {
                gravity = Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL
                // Over Home this has to clear the shelf of tiles, which fills the bottom 150–180 dp
                // (MiTV, 1080p: the row starts about 178 px up); 96 dp sat across the tiles. Over a
                // video app the same 190 dp is still above the subtitle line and a player's bottom
                // bar, and well below the picture's middle.
                y = dp(190)
            }
            runCatching { wm.addView(view, params) }.onFailure {
                DiagLog.i("could not put up the warning before the lock: ${it.message}")
                return
            }
            plate = view
            view.alpha = 0f
            view.animate().alpha(1f).setDuration(320).start()
            DiagLog.i("warning before the lock: $text")
        } else {
            view.animate().alpha(1f).setDuration(200).start()
        }
        handler.postDelayed(takeDown, SHOW_MS)
    }

    private fun remove() {
        handler.removeCallbacks(takeDown)
        val view = plate ?: return
        plate = null
        // Under a lock screen that has just come up, or over a video app that has been left: fade
        // rather than blink, and take the window down even if the animation is cut short.
        runCatching {
            val wm = view.context.getSystemService(Context.WINDOW_SERVICE) as WindowManager
            view.animate().alpha(0f).setDuration(260).withEndAction {
                runCatching { if (view.isAttachedToWindow) wm.removeViewImmediate(view) }
            }.start()
        }
    }
}
