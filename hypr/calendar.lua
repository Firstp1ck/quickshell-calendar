hl.window_rule({
    name = "pypr-calendar-float",
    match = { class = "quickshell.calendar" },
    float = true,
    border_size = 0,
})

hl.window_rule({
    name = "calendar-window-float",
    match = { class = "quickshell.calendar.window" },
    float = true,
    center = true,
    border_size = 0,
})
