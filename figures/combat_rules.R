# Solaris combat, old rules versus new: who takes the star.
#
# Scenario throughout is carrier -> star (c2s) with the defender bonus enabled,
# i.e. the default `specialGalaxy.defenderBonus === "enabled"`, worth +1 weapons
# to the defender (common/src/services/technology.ts, getDefenderBonus).
# No specialists, no asteroid field, no weapons buffs or debuffs.
#
# OLD  server/services/combat.ts @ e9b928e2ff, CombatService.calculate(),
#      isTurnBased = TRUE. A closed form over whole turns: the defender fires
#      first, so the attacker loses one swing (defenderAdditionalTurns = 1),
#      and the defender takes the branch on ties (defenderTurns <= attackerTurns).
#
# NEW  common/src/services/combat.ts @ master, calculateBasic() -> combatLoop()
#      -> calculateIncomingDamages(). Both sides fire simultaneously each round;
#      a side's damage is clamped to its own remaining ships, except that the
#      defender keeps its bonus on top of the clamp. Loops until at most one
#      side still has ships. Attacker wins iff shipsAfter(atk) > shipsAfter(def).

suppressPackageStartupMessages(library(ggplot2))

OUT <- "figures"

DEFENDER_BONUS <- 1L
WEAPONS <- 1:6

# Slots 1 and 2 of the validated default categorical palette, plus a neutral for
# "unchanged". The two-colour set passes all-pairs CVD (dE 24.7) and
# normal-vision (dE 33.6) separation on a light surface.
COL_ATTACKER <- "#eb6834"
COL_DEFENDER <- "#2a78d6"
COL_SAME     <- "#d5d4cd"

# ----------------------------------------------------------------- rules ----

old_attacker_wins <- function(A, D, aw, dw) {
    defend_power <- dw + DEFENDER_BONUS
    attack_power <- aw

    defender_turns <- ceiling(A / defend_power)   # turns to empty the attacking fleet
    attacker_turns <- ceiling(D / attack_power)   # turns to empty the star

    # calculate() takes the defender branch whenever defenderTurns <=
    # attackerTurns, and that branch zeroes the attacker outright.
    defender_turns > attacker_turns
}

new_attacker_wins <- function(A, D, aw, dw) {
    a <- A
    d <- D

    repeat {
        live <- a > 0 & d > 0
        if (!any(live)) break

        # Damage is clamped to the firing side's own remaining ships. The
        # defender adds its bonus after the clamp, so a 1-ship star at any
        # weapons level still lands 2 damage.
        to_d <- pmin(aw, a)
        to_a <- pmin(dw + DEFENDER_BONUS, d + DEFENDER_BONUS)

        a <- ifelse(live, pmax(0, a - to_a), a)
        d <- ifelse(live, pmax(0, d - to_d), d)
    }

    a > d
}

build <- function(ships) {
    g <- expand.grid(A = ships, D = ships, aw = WEAPONS, dw = WEAPONS)
    g$old <- old_attacker_wins(g$A, g$D, g$aw, g$dw)
    g$new <- new_attacker_wins(g$A, g$D, g$aw, g$dw)
    g
}

# ------------------------------------------------------------------ draw ----

base_theme <- function() {
    theme_minimal(base_size = 9) +
        theme(
            panel.grid.minor = element_blank(),
            panel.grid.major = element_line(colour = "#ecebe5", linewidth = 0.25),
            panel.border     = element_rect(colour = "#dcdbd4", fill = NA, linewidth = 0.3),
            panel.spacing    = unit(3, "pt"),
            strip.text       = element_text(colour = "#52514e", size = 8),
            axis.text        = element_text(colour = "#8a8980", size = 6),
            axis.title       = element_text(colour = "#52514e", size = 9),
            legend.position  = "bottom",
            legend.title     = element_blank(),
            legend.text      = element_text(colour = "#0b0b0b", size = 9),
            plot.background  = element_rect(fill = "#fcfcfb", colour = NA),
            plot.margin      = margin(6, 6, 4, 6)
        )
}

LAB_X <- "Attacker ships   (facet columns: attacker weapons)"
LAB_Y <- "Defender ships   (facet rows: defender weapons)"

winner_plot <- function(g, col, breaks, psize) {
    lv <- c("Attacker takes the star", "Defender holds")
    g$winner <- factor(ifelse(g[[col]], lv[1], lv[2]), levels = lv)

    ggplot(g, aes(A, D, colour = winner)) +
        geom_point(size = psize, shape = 16) +
        facet_grid(dw ~ aw) +
        scale_colour_manual(values = setNames(c(COL_ATTACKER, COL_DEFENDER), lv),
                            drop = FALSE) +
        scale_x_continuous(breaks = breaks) +
        scale_y_continuous(breaks = breaks) +
        coord_fixed() +
        guides(colour = guide_legend(override.aes = list(size = 2.6))) +
        labs(x = LAB_X, y = LAB_Y) +
        base_theme()
}

diff_plot <- function(g, breaks, psize) {
    lv <- c("Same outcome",
            "Old: attacker  ->  New: defender",
            "Old: defender  ->  New: attacker")
    g$shift <- factor(
        ifelse(g$old == g$new, lv[1], ifelse(g$old, lv[2], lv[3])),
        levels = lv)

    ggplot(g, aes(A, D, colour = shift)) +
        geom_point(size = psize, shape = 16) +
        facet_grid(dw ~ aw) +
        scale_colour_manual(values = setNames(c(COL_SAME, COL_DEFENDER, COL_ATTACKER), lv),
                            drop = FALSE) +
        scale_x_continuous(breaks = breaks) +
        scale_y_continuous(breaks = breaks) +
        coord_fixed() +
        guides(colour = guide_legend(override.aes = list(size = 2.6), nrow = 1)) +
        labs(x = LAB_X, y = LAB_Y) +
        base_theme()
}

save_svg <- function(p, file) {
    ggsave(file.path(OUT, file), p, device = svglite::svglite,
           width = 8.6, height = 9.2, bg = "#fcfcfb")
    cat("wrote", file.path(OUT, file), "\n")
}

# ------------------------------------------------------------------ main ----

grids <- list(
    list(tag = "1-20",   ships = 1:20,             breaks = c(5, 10, 15, 20),  psize = 1.05),
    list(tag = "25-500", ships = seq(25, 500, 25), breaks = c(100, 300, 500),  psize = 1.05)
)

for (gr in grids) {
    g <- build(gr$ships)

    save_svg(winner_plot(g, "old", gr$breaks, gr$psize),
             sprintf("combat-old-ships-%s.svg", gr$tag))
    save_svg(winner_plot(g, "new", gr$breaks, gr$psize),
             sprintf("combat-new-ships-%s.svg", gr$tag))
    save_svg(diff_plot(g, gr$breaks, gr$psize),
             sprintf("combat-shift-ships-%s.svg", gr$tag))

    cat(sprintf("  grid %s: attacker takes the star in %.1f%% of cells (old) vs %.1f%% (new); %.1f%% flip\n",
                gr$tag, 100 * mean(g$old), 100 * mean(g$new), 100 * mean(g$old != g$new)))
}
