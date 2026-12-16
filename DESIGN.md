---
name: Warden
description: A study notebook on a Linux desktop that keeps a focus session when the student asks it to.
colors:
  desk: "#ece9f1"
  paper: "#ffffff"
  ink: "#2b2b33"
  ink-quiet: "#625f70"
  rule: "#e4e1ea"
  rule-strong: "#cfcbd8"
  field-edge: "#8d8a9a"
  dots: "#d6d2df"
  wash: "#f6f4f9"
  late: "#a3203f"
  ok: "#2f8a5a"
  highlighter-yellow: "#f7d774"
  highlighter-mint: "#9ed9b8"
  highlighter-pink: "#f4a6b8"
  highlighter-blue: "#a9c8f2"
  highlighter-lavender: "#cdb8f0"
  highlighter-peach: "#f9c29a"
typography:
  display:
    fontFamily: "Gaegu, Comic Neue, cursive"
    fontSize: "40px"
    fontWeight: 700
    lineHeight: 1.05
    letterSpacing: "-0.01em"
  headline:
    fontFamily: "Gaegu, Comic Neue, cursive"
    fontSize: "27px"
    fontWeight: 700
    lineHeight: 1.05
    letterSpacing: "-0.01em"
  title:
    fontFamily: "Gaegu, Comic Neue, cursive"
    fontSize: "22px"
    fontWeight: 700
    lineHeight: 1.05
    letterSpacing: "-0.01em"
  brand:
    fontFamily: "Gaegu, Comic Neue, cursive"
    fontSize: "28px"
    fontWeight: 700
    lineHeight: 1
    letterSpacing: "-0.01em"
  figure:
    fontFamily: "Figtree, system-ui, sans-serif"
    fontSize: "34px"
    fontWeight: 700
    lineHeight: 1
    letterSpacing: "-0.02em"
    fontFeature: "tnum"
  body:
    fontFamily: "Figtree, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 400
    lineHeight: 1.5
  nav:
    fontFamily: "Figtree, system-ui, sans-serif"
    fontSize: "15px"
    fontWeight: 600
    lineHeight: 1.2
  label:
    fontFamily: "Figtree, system-ui, sans-serif"
    fontSize: "12.5px"
    fontWeight: 700
    lineHeight: 1.5
  meta:
    fontFamily: "Figtree, system-ui, sans-serif"
    fontSize: "13.5px"
    fontWeight: 600
    lineHeight: 1.5
    fontFeature: "tnum"
rounded:
  code: "4px"
  check: "5px"
  field: "8px"
  fieldset: "10px"
  sheet: "12px"
  block: "14px"
  pill: "999px"
spacing:
  dot-grid: "24px"
  row-gap: "14px"
  block-pad: "24px 26px"
  main-pad: "26px 44px 64px"
  column-gap: "64px"
components:
  button:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    typography: "{typography.nav}"
    rounded: "{rounded.pill}"
    padding: "0 16px"
    height: "36px"
  button-hover:
    backgroundColor: "{colors.wash}"
  button-primary:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.paper}"
    rounded: "{rounded.pill}"
    padding: "0 22px"
    height: "42px"
  button-link:
    textColor: "{colors.ink}"
    padding: "2px 1px"
  input:
    backgroundColor: "{colors.paper}"
    textColor: "{colors.ink}"
    rounded: "{rounded.field}"
    padding: "0 12px"
    height: "42px"
  checkbox:
    backgroundColor: "{colors.paper}"
    rounded: "{rounded.check}"
    size: "19px"
  checkbox-checked:
    backgroundColor: "{colors.highlighter-yellow}"
  start-block:
    backgroundColor: "{colors.paper}"
    rounded: "{rounded.block}"
    padding: "{spacing.block-pad}"
  sheet:
    backgroundColor: "{colors.paper}"
    rounded: "{rounded.sheet}"
  streak-dot:
    backgroundColor: "{colors.paper}"
    size: "30px"
  streak-dot-on:
    backgroundColor: "{colors.highlighter-mint}"
  ink-swatch:
    size: "20px"
---

# Design System: Warden

## Overview

**Creative North Star: "The Highlighter Study Notes"**

The window is a page of a student's best study notes, not a dashboard. A white dot-grid sheet lies on a lavender-grey desk; everything on it is written in ink, and the only colour comes from mild highlighters. Each highlighter belongs to a subject, and progress is drawn as a highlighter stroke across the thing it measures: hours across a subject's name, today's minutes across the goal figure, the current tab across its label. Yellow does double duty as "you are here".

Density is a calm notebook page: one sheet, a tab row at its top edge, a handwritten page title, then two columns of lists separated by dashed ruled lines. Nothing sits in a stat card. Containers are rare and earn their border: the start block (and the running-session page that replaces it) is the one outlined, taped-down block on the sheet. The handwriting face is kept for headings and the brand; every figure, label and control is in a clean sans with tabular numbers, so the notebook stays legible as a tool.

The tone must never read as surveillance or nagging. Warden's state is a small dot and a quiet sentence under the start block, not a banner; lateness is the only colour that is not a highlighter.

**Key Characteristics:**
- Dot-grid paper sheet (24px grid) on a lavender-grey desk, one soft lift between them.
- Ink for all text and outlines; six mild highlighters are the only decorative colour, one per subject.
- Highlighter strokes are the data mark: ragged-edged, slightly tilted, swept in once on load.
- Handwritten Gaegu headings over Figtree text; tabular figures for every minute and hour.
- Dashed ruled lines between list rows; solid ink outlines only on the block that matters.
- One strip of washi tape holds the start block to the page.

## Colors

Ink on white paper over a cool lavender-grey desk, with six pastel highlighters as the only colour and two status inks for late and running.

### Primary
- **Notebook Ink** (`ink`): all body text, headings, the primary pill's fill, checkbox and button outlines, focus outlines, the today marker on the streak and calendar. It is the voice of the page.

### Secondary
- **Highlighter Yellow** (`highlighter-yellow`): a subject colour and also "you are here": the current tab, today's row in the week chart, today's goal stroke, checked checkboxes, text selection, the focus halo on fields, link hover.
- **Highlighter Mint, Pink, Blue, Lavender, Peach** (`highlighter-mint`, `highlighter-pink`, `highlighter-blue`, `highlighter-lavender`, `highlighter-peach`): subject colours, chosen per subject from a row of ink swatches. Mint also fills studied days in the streak and calendar. Pink, at 70% opacity, is the washi tape.

### Tertiary
- **Late Crimson** (`late`): overdue due-dates and the Warden-off state dot. Text-safe on paper (7.4:1).
- **Running Green** (`ok`): the small Warden-ready state dot only. Not a text colour.

### Neutral
- **Lavender Desk** (`desk`): the window background behind the sheet; also the scrollbar thumb's surround.
- **Paper** (`paper`): the sheet, blocks, fields, buttons, tables.
- **Quiet Ink** (`ink-quiet`): dates, labels, unselected tabs, meta figures, empty-state copy (6.2:1 on paper).
- **Faint Rule** (`rule`): the hairline under the tab row; the "no subject" stroke.
- **Field Edge** (`field-edge`): the 1.5px outline of text fields, selects and date fields at rest (3.4:1 on paper, so the box reads as a control).
- **Strong Rule** (`rule-strong`): dashed row dividers, fieldset and profile dashes, empty streak circles, scrollbar thumb.
- **Dot Grey** (`dots`): the dot grid printed on the sheet.
- **Wash** (`wash`): button hover, code and pre backgrounds.

### Named Rules
**The Highlighter-Only Rule.** Decorative colour comes only from the six highlighters, and each one stands for a subject. Late Crimson and Running Green carry status, never decoration. No gradients, no tinted cards.

**The Yellow Is Here Rule.** Yellow marks where the student is: current tab, today, the checked box, the focused field. When yellow is also a subject, the subject stroke and the "here" stroke are the same mark; never invent a second "current" colour.

**The Ink On Highlighter Rule.** Text over a highlighter is always Notebook Ink, never white; every highlighter clears 7:1 under ink.

## Typography

**Display Font:** Gaegu 700 (with Comic Neue, cursive), self-hosted
**Body Font:** Figtree variable 400 to 700 (with system-ui, sans-serif), self-hosted
**Label/Mono Font:** ui-monospace (with JetBrains Mono, monospace) for code only

**Character:** A rounded handwritten bold for what the student would write at the top of a page, over a friendly geometric sans for everything that has to be read fast or compared.

### Hierarchy
- **Display** (Gaegu 700, 40px, 1.05): the page title, one per tab (Today, Tracker, Tasks).
- **Headline** (Gaegu 700, 27px, 1.05): section heads such as "Today's goal", "Due soon", "This week". The running session's task is set larger (36px) in the same face.
- **Title** (Gaegu 700, 22px, 1.05): sub-sections.
- **Brand** (Gaegu 700, 28px, 1): the "Warden" wordmark at the left of the tab row.
- **Figure** (Figtree 700, 34px, -0.02em, tabular): the headline number, e.g. today's minutes inside the goal stroke. The session countdown uses the same treatment at 44px.
- **Body** (Figtree 400, 15px, 1.5): list items, notes (max 72ch), descriptions.
- **Nav** (Figtree 600, 15px): study tabs and buttons; Warden's own tabs at 13.5px.
- **Label** (Figtree 700, 12.5px, Quiet Ink): field labels and table headers. Sentence case, no tracking.
- **Meta** (Figtree 600, 13.5px, tabular, Quiet Ink): due dates, day names, dates. In a Gaegu heading, any id or time that follows the words drops to Figtree 600 15px Quiet Ink, tabular (Sessions headings), so numbers never set in the hand.

### Named Rules
**The Hand For Headings Rule.** Gaegu is for page titles, section heads, the brand and the running task, nothing else. Numbers, labels, controls and body copy are always Figtree.

**The Tabular Minutes Rule.** Every minute, hour, date and countdown uses tabular figures so columns of time line up.

## Layout

One sheet fills the window with 14px of desk showing around it. The tab row sits at the sheet's top edge (sticky, 62px tall, 40px side padding): brand, then the study tabs (Today, Tracker, Tasks, Sessions) with 22px gaps, then Warden's own tabs (Status, Override, Explain, Labels) pushed right and separated by a dashed vertical rule. Content is centred at max 1180px with 26px/44px/64px padding.

Pages open with a page head: the display title left, a quiet date right, baselines aligned. Below, two columns (equal, or 1.35:1 when the left holds the start block or charts) with a 64px gutter. Lists are grids of rows 36 to 46px tall, each a label on the left and a right-aligned tabular figure or action on the right, separated by dashed rules. Form rows (start block, add task) are grids of labelled fields with the action aligned to the field bottoms, 14px gaps.

The dot grid is 24px; vertical rhythm is loose rather than locked to it. At 960px and below the columns stack, Warden's tabs wrap under the study tabs, and form rows collapse to two columns with the main field full width.

## Elevation & Depth

The page is flat paper. The one lift is the sheet off the desk; everything on the sheet is flat and separated by ink outlines, dashed rules or space. The washi tape suggests physical layering without a shadow.

### Shadow Vocabulary
- **Sheet lift** (`box-shadow: 0 1px 2px rgb(60 50 90 / 0.08), 0 12px 32px rgb(60 50 90 / 0.12)`): the sheet on the desk. Used once.
- **Field focus halo** (`box-shadow: 0 0 0 3px rgb(247 215 116 / 0.75)`): a yellow highlighter ring around a focused field, with its border turned ink.
- **Swatch ring** (`box-shadow: 0 0 0 1px` Strong Rule, `0 0 0 2px` Ink when chosen): the outline on subject ink swatches.

### Named Rules
**The One Lift Rule.** Only the sheet casts a shadow. Blocks, cards and menus on the sheet stay flat; rings are outlines, not elevation.

## Shapes

Soft, hand-made corners. Pills for buttons (999px), 8px for fields and notes, 12px for the sheet, 14px for the taped block, 5px for checkboxes, circles for streak days, calendar days, swatches and the Warden state dot. Outlines are 1.5px throughout (1.8px on checkboxes, 2px for the "today" circle). Dividers are dashed; the only solid lines are ink outlines on things you act on and the hairline under the tab row.

Highlighter strokes are deliberately imperfect: an asymmetric elliptical radius (3px 9px 4px 10px / 8px 3px 9px 4px), a -0.7deg tilt, and an inset that leaves the top fifth of the text clear, so they read as a marker pass rather than a bar.

## Components

### Buttons
Rounded, inked, and few per screen.
- **Shape:** full pill (999px), 1.5px ink outline.
- **Default:** paper fill, ink text, Figtree 600, 36px tall. Hover washes to Wash; press nudges down 1px (160ms, the house ease).
- **Primary:** ink pill, paper text, 42px tall, 22px padding. One per view: "Start with Warden", "Add task". Hover lightens to a softer ink.
- **Link:** no box; ink text with a 1.5px Strong Rule underline offset 4px. Hover lays a yellow highlighter under the lower half of the text and darkens the underline to ink. A quiet variant uses Quiet Ink at weight 500 for secondary row actions (Remove, Edit).
- **Disabled:** 45% opacity, no press motion.

### Inputs / Fields
- **Style:** paper box, 8px radius, 42px tall, 12px side padding, 1.5px Field Edge outline, placeholder a mid grey (#75727f), with a 12.5px bold Quiet Ink label stacked 5px above. Selects carry a drawn ink chevron; date fields replace the browser picker with a drawn ink calendar glyph that highlights yellow on hover.
- **Focus:** border turns ink and a 3px yellow halo appears; no outline.
- **Checkbox:** 19px, 5px radius, 1.8px ink outline; checked fills Highlighter Yellow with an ink tick.
- **Disabled:** 45% opacity.

### Navigation
- **Tabs:** text only, Figtree 600, Quiet Ink, ink on hover. The current tab is ink with a yellow highlighter stroke across the lower 40% of its label, tilted slightly (176deg band). Warden's tabs are smaller (13.5px) and grouped right behind a dashed divider.

### Start Block (signature)
The one outlined container: paper, 1.5px ink outline, 14px radius, held to the sheet by a strip of pink washi tape (124 by 26px, pink at 70%, dotted white ends, tilted -3.5deg) overlapping its top edge. Holds the task field, minutes, subject select and primary pill on one row, with the options row beneath. While a session runs, the session page takes its place with the same frame and tape, and the goal and due columns are hidden so the page is that session: the task in Gaegu, the countdown as a 44px figure, a draining stroke in the subject's ink across a dashed baseline for time left, and the actions.

### Highlighter Stroke (signature)
The notebook's one data mark. Behind a label it covers the text; with a fraction it runs across the row to that share of the largest value (hours per subject, today's minutes toward the goal, time left in a session). Colour is the subject's highlighter; no subject is Faint Rule. Today's goal is a yellow stroke laid across the figure text itself ("1 h 35 of 3 h 00"), covering the share reached; at zero no stroke is drawn, and there is no separate track. It sweeps in left to right once (760ms, clip-path, the house ease). In the week chart, each day is a track of segments, one per subject, with a dashed ink goal line; the Today row's label carries the yellow "you are here" mark.

### Lists
Rows separated by 1px dashed Strong Rule, label left, tabular figure or action right. Due-soon rows lead with a checkbox; overdue dates turn Late Crimson. A finished task is struck through in Quiet Ink at 1.5px and its text goes quiet; crimson never marks done. Tables (Warden's app table, history) use the same dashed rows under a 1.5px ink header rule, with no row hover tint, and show only columns some row fills. Streak rows are seven 30px circles, filled mint when studied, today ringed in 2px ink, two-letter day names beneath.

### Notes
Inline messages, not toasts: 8px radius, 10px by 14px padding, max 72ch. Status notes sit on a pale yellow, warnings on a pale pink with dark crimson text.

### Subject Ink Swatches
Six 20px circles in the subject's row, each a highlighter with a paper ring and a 1px Strong Rule outline; the chosen one is ringed in 2px ink.

## Do's and Don'ts

### Do:
- **Do** show any quantity of study time as a highlighter stroke across the thing it measures, in that subject's colour.
- **Do** keep yellow as the "you are here" mark: current tab, today, checked, focused.
- **Do** set every minute, hour and date in Figtree with tabular figures, right-aligned in its row.
- **Do** separate list rows with 1px dashed Strong Rule and keep solid 1.5px ink outlines for buttons, checkboxes and the start block; fields rest on Field Edge and turn ink on focus.
- **Do** keep Warden's state as a quiet line with a 9px state dot beneath the start block.
- **Do** honour reduced motion: strokes appear without the sweep.

### Don't:
- **Don't** build stat cards, a sidebar, or a big timer card; the page is notes, not a dashboard.
- **Don't** add colour outside the six highlighters except Late Crimson and Running Green for status.
- **Don't** put white text on a highlighter, or use Gaegu for numbers, labels or controls.
- **Don't** give anything on the sheet a shadow; the sheet's lift is the only one.
- **Don't** add more than one strip of washi tape to a view; it marks the block that starts a session.
- **Don't** phrase Warden's state as a warning or a watch; it is a calm sentence, never a banner.
