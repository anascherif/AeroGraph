# Recorded motion traces

Accelerometer traces from a real phone, for `fall-detector.test.mts`.
Record them on the phone page with `?record-motion=1`, then tap
"Save motion". Each file is `{"label": "...", "expected": "fall" | null,
"samples": [{"t", "x", "y", "z"}, ...]}` with `t` in ms and m/s² including
gravity.

Wanted: phone dropped onto a bed from chest height while held, sitting down
hard, 30 s of walking, phone put down hard on a table.
