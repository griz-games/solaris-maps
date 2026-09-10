# Time-to-game-start for 32-player Solaris games.
#
# Definitions (as specified):
#   creation date   = the game's own startDate column
#   game start      = the NEXT game's startDate, minus 1 minute
#   time to start   = game start - creation date, in days
# The last row has no successor and is dropped. Sample restricted to
# creation dates from 2023 Q2 onwards.

CSV <- "32_freq.csv"
SVG <- file.path("figures", "32_freq_quarter_coefs.svg")

COVID_FROM <- as.POSIXct("2020-03-15", tz = "UTC")  # first Western stay-at-home orders
COVID_TO   <- as.POSIXct("2021-06-30", tz = "UTC")  # last of them broadly lifted

# ---------------------------------------------------------------- derive ----

raw <- read.csv(CSV, stringsAsFactors = FALSE)
raw$startDate <- as.POSIXct(raw$startDate, format = "%Y-%m-%dT%H:%M:%OSZ", tz = "UTC")
raw <- raw[order(raw$startDate), ]

n <- nrow(raw)
raw$creation   <- raw$startDate
raw$game_start <- c(raw$startDate[-1], NA) - 60          # next game's start, less 1 min
raw$days       <- as.numeric(difftime(raw$game_start, raw$creation, units = "days"))

# Diagnostic only: the Mongo _id encodes when the game was really made. Solaris
# spawns the next game the moment the current one fills, so a contiguous series
# has oid(i+1) about six hours before startDate(i). A larger gap means a game is
# missing from the scrape and that row's `days` spans two games, not one.
raw$oid <- as.POSIXct(strtoi(substr(raw$id, 1, 8), 16L), origin = "1970-01-01", tz = "UTC")
lead_oid <- c(raw$oid[-1], NA)
raw$contiguous <- abs(as.numeric(difftime(raw$startDate, lead_oid, units = "hours")) - 6) < 6

# ------------------------------------------------------------- covariates ----

d <- raw[!is.na(raw$days) & raw$creation >= as.POSIXct("2023-04-01", tz = "UTC"), ]

yr  <- as.integer(format(d$creation, "%Y"))
qtr <- (as.integer(format(d$creation, "%m")) - 1L) %/% 3L + 1L

d$period <- sprintf("%dQ%d", yr, qtr)                    # 3-month bin of creation date
d$t      <- (yr - min(yr)) * 4L + (qtr - 1L)             # linear trend, in quarters
d$season <- factor(paste0("Q", qtr), levels = c("Q1", "Q2", "Q3", "Q4"))
d$covid  <- d$creation >= COVID_FROM & d$creation <= COVID_TO

# --------------------------------------------------------------- regress ----

# Seasonality enters as the quarter-of-year factor; its Q4 level is the holiday
# control. The 3-month period bin enters as a linear trend rather than 23 dummies,
# so covid and the seasonal terms stay identified.
has_covid <- length(unique(d$covid)) > 1
form <- if (has_covid) days ~ t + season + covid else days ~ t + season
fit <- lm(form, data = d)

cat("Rows in file:", n, " modelled:", nrow(d),
    " span:", format(min(d$creation), "%Y-%m-%d"), "to", format(max(d$creation), "%Y-%m-%d"), "\n")
cat("Non-contiguous rows in sample (span a missing game):", sum(!d$contiguous), "\n")
if (!has_covid) cat("COVID: no stay-at-home days after 2023-01-01, so the term is\n",
                    "       constant (all FALSE) and is not estimable in this sample.\n")
cat("\n"); print(summary(fit))

# --------------------------------------------- per-quarter effect + error ----

grid <- data.frame(t = seq(min(d$t), max(d$t)))
grid$period <- sprintf("%dQ%d", min(yr) + grid$t %/% 4L, grid$t %% 4L + 1L)
grid$season <- factor(paste0("Q", grid$t %% 4L + 1L), levels = levels(d$season))
if (has_covid) grid$covid <- FALSE
grid$n <- as.integer(table(factor(d$period, levels = grid$period)))

# Effect of each quarter relative to the first, as a linear combination of the
# fitted coefficients; the intercept cancels in the contrast.
X <- model.matrix(delete.response(terms(fit)), grid)
C <- sweep(X, 2, X[1, ])
grid$est <- as.vector(C %*% coef(fit))
grid$se  <- sqrt(pmax(0, diag(C %*% vcov(fit) %*% t(C))))
grid$lo  <- grid$est - 1.96 * grid$se
grid$hi  <- grid$est + 1.96 * grid$se

# The zero line is the model's fitted queue for the reference quarter. Take it from a
# prediction at that quarter's own design row, not from the intercept: the reference is
# whichever quarter the sample starts in, and only if that were t = 0 in season Q1
# would the intercept be the same number.
base_period <- grid$period[1]
base_label  <- sub("Q", " Q", base_period)
base_n      <- grid$n[1]
base_obs    <- mean(d$days[d$period == base_period])
base_fit    <- unname(predict(fit, newdata = grid[1, ]))

cat("\nQuarter effects relative to", grid$period[1], "(days), with 95% CI:\n")
print(format(grid[, c("period", "n", "est", "se", "lo", "hi")], digits = 3), row.names = FALSE)

# ------------------------------------------------------------------ plot ----

library(ggplot2)

INK <- "#1f2430"; MUTED <- "#8a8f9a"; ACCENT <- "#2f6f9f"

grid$period  <- factor(grid$period, levels = grid$period)
grid$sampled <- ifelse(grid$n > 0, "games created", "no games created")

# Only carry the sampled/unsampled distinction into the legend if it actually varies.
point_layer <- if (any(grid$n == 0)) {
  list(geom_point(aes(fill = sampled, size = sampled), shape = 21,
                  colour = ACCENT, stroke = 0.7),
       scale_fill_manual(values = c("games created" = ACCENT, "no games created" = "white"),
                         name = NULL),
       scale_size_manual(values = c("games created" = 3, "no games created" = 2),
                         name = NULL))
} else {
  geom_point(shape = 21, fill = ACCENT, colour = ACCENT, stroke = 0.7, size = 3)
}

p <- ggplot(grid, aes(x = period, y = est)) +
  geom_hline(yintercept = 0, linetype = "dashed", colour = MUTED, linewidth = 0.4) +
  geom_linerange(aes(ymin = lo, ymax = hi), colour = ACCENT, linewidth = 0.8) +
  point_layer +
  labs(
    title   = "Change in Time to start for 32p by quarter",
    x       = "Quarter of game creation",
    y       = sprintf("Change\ncompared\nto %s", base_label),
    caption = sprintf("Change relative to model's fitted %s queue of %.1f days",
                      base_label, base_fit)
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
    axis.title.y    = element_text(colour = INK, angle = 0, vjust = 0.5, hjust = 0.5,
                                   lineheight = 1.1, margin = margin(r = 8)),
    axis.text.x     = element_text(angle = 0, vjust = 1, hjust = 0.5, size = 8),
    panel.grid.minor = element_blank(),
    panel.grid.major.x = element_blank(),
    panel.grid.major.y = element_line(colour = "#e6e8ec", linewidth = 0.4),
    legend.position = "top",
    legend.justification = "left",
    legend.text     = element_text(size = 8, colour = MUTED),
    plot.margin     = margin(14, 16, 10, 10)
  )

if (!dir.exists(dirname(SVG))) dir.create(dirname(SVG), recursive = TRUE)
ggsave(SVG, p, width = 9, height = 5.4, device = svglite::svglite)

cat("\nWrote", SVG, "\n")
