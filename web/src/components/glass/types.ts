/** One glass drawing on the 24px grid: a solid body behind and a frosted glass pane in front.
    Both are filled outlines (nonzero; holes are wound the other way). */
export type GlassIcon = { body: string; pane: string }

/** Colour families for the body. `hue` takes its hue from a number (projects, people, packs). */
export type GlassTone = 'graphite' | 'accent' | 'amber' | 'green' | 'red' | 'hue'
