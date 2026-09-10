# Are AFK players related to how long a 32-player game queued?
#
# The scatter with the time trend partialled out of both variables. The colour is the
# confound it removes - AFK has fallen over the years while queues have lengthened, so
# time alone pushes a negative correlation through the raw data and cancels the
# positive within-period one. The raw statistics are still printed for comparison.

library(ggplot2)

CSV <- "32_freq.csv"
SVG <- file.path("figures", "32_freq_afk_queue.svg")

INK <- "#1f2430"; MUTED <- "#8a8f9a"; ACCENT <- "#2f6f9f"

# ---------------------------------------------------------------- derive ----

raw <- read.csv(CSV, stringsAsFactors = FALSE)
raw$startDate <- as.POSIXct(raw$startDate, format = "%Y-%m-%dT%H:%M:%OSZ", tz = "UTC")
raw <- raw[order(raw$startDate), ]

raw$creation <- raw$startDate
raw$days     <- as.numeric(difftime(c(raw$startDate[-1], NA) - 60, raw$creation, units = "days"))

# Drop rows whose queue spans a game missing from the scrape. The _id encodes when a
# game was really made, and Solaris makes the next one as the current fills, so a
# contiguous pair has oid(i+1) about six hours before startDate(i). Two 2021 rows that
# fail this carry ~100-day queues and Cook's distances above 1.5; they alone produce
# the apparent raw correlation.
raw$oid <- as.POSIXct(strtoi(substr(raw$id, 1, 8), 16L), origin = "1970-01-01", tz = "UTC")
raw$contiguous <- abs(as.numeric(difftime(raw$startDate, c(raw$oid[-1], NA),
                                          units = "hours")) - 6) < 6

a <- raw[!is.na(raw$days) & raw$contiguous, ]
a$year <- as.numeric(format(a$creation, "%Y")) +
          (as.numeric(format(a$creation, "%j")) - 1) / 365
a$tq <- as.numeric(a$creation) / (86400 * 91.31)   # time index, in quarters

# ------------------------------------------------------------ detrend ----

a$q_resid   <- resid(lm(days ~ tq, data = a))
a$afk_resid <- resid(lm(afkPlayers ~ tq, data = a))

ct  <- cor.test(a$days, a$afkPlayers)
fit <- lm(afkPlayers ~ days + tq, data = a)
pr  <- cor(a$q_resid, a$afk_resid)

cat(sprintf("n = %d\n", nrow(a)))
cat(sprintf("raw        r = %+.3f  p = %.3f\n", ct$estimate, ct$p.value))
cat(sprintf("detrended  r = %+.3f  p = %.4f  slope = %+.3f afk per queue-day\n",
            pr, summary(fit)$coef[2, 4], coef(fit)[2]))

# ---------------------------------------------------------------- plot ----

p <- ggplot(a, aes(x = q_resid, y = afk_resid)) +
  geom_smooth(method = "lm", formula = y ~ x, colour = ACCENT,
              fill = ACCENT, alpha = 0.12, linewidth = 0.8) +
  geom_point(aes(colour = year), shape = 16, size = 2.6, alpha = 0.85,
             position = position_jitter(width = 0, height = 0.16, seed = 1)) +
  scale_colour_gradient(low = "#9dc2dd", high = "#0e3149", name = "Year",
                        breaks = 2021:2026, labels = 2021:2026) +
  labs(
    title   = "Queue length, residual v. AFK players residual",
    x       = "Queue length, residual (days)",
    y       = "AFK players, residual",
    caption = sprintf(paste0("Both variables residualised on date. %d games, 2021-2026. ",
                             "Partial r = %+.2f, p = %.3f, %+.2f AFK per queue-day. ",
                             "Band is 95%% CI."),
                      nrow(a), pr, summary(fit)$coef[2, 4], coef(fit)[2])
  ) +
  theme_minimal(base_size = 11) +
  theme(
    plot.title      = element_text(face = "bold", size = 14, colour = INK,
                                   margin = margin(b = 12)),
    plot.title.position = "plot",
    plot.caption    = element_text(size = 8, colour = MUTED, hjust = 0,
                                   margin = margin(t = 12)),
    plot.caption.position = "plot",
    axis.title.x    = element_text(colour = INK, margin = margin(t = 8)),
    axis.title.y    = element_text(colour = INK, margin = margin(r = 8)),
    panel.grid.minor = element_blank(),
    panel.grid.major = element_line(colour = "#e6e8ec", linewidth = 0.4),
    legend.position = "bottom",
    legend.justification = "left",
    legend.title    = element_text(size = 9, colour = INK),
    legend.text     = element_text(size = 8, colour = MUTED),
    legend.key.width  = unit(30, "pt"),
    legend.key.height = unit(8, "pt"),
    plot.margin     = margin(14, 16, 10, 10)
  )

if (!dir.exists(dirname(SVG))) dir.create(dirname(SVG), recursive = TRUE)
ggsave(SVG, p, width = 8, height = 5.2, device = svglite::svglite, bg = "white")
cat("\nWrote", SVG, "\n")
