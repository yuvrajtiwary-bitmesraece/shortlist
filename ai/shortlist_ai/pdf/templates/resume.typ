// SPDX-FileCopyrightText: 2026 Yuvraj Tiwary
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Resume template (spec 3.7). The data arrives as JSON in sys.inputs.data (see
// pdf/renderer.py). Every value is a string, a list, a number or none, and Typst inserts
// strings as plain text: a "#" or "*" in a bullet prints as itself, it's never markup.
//
// The layout follows a classic one-page resume: the name in blue over two contact lines,
// blue section headings with a rule under them, each entry as a bold line with its dates
// on the right and an italic line under it, and plain bullets. One column, no tables or
// icons, so applicant tracking systems read it top to bottom. Links show as words (a
// project's "GitHub", a pull request's "#123"), never as raw addresses.
//
// The fonts are XCharter (pdf/fonts, Bitstream Charter's free license); system fonts are
// ignored. `data.density` (0 to 4) tightens type and spacing step by step when the
// content would run past one page; 0 is the roomiest.
#let data = json(bytes(sys.inputs.data))

#let accent = rgb("#1f3a60")
#let linkblue = rgb("#2a5aa8")
#let muted = rgb("#6b7280")

#let dense = (
  (size: 10.2pt, margin-x: 0.55in, margin-y: 0.45in, gap: 1.45em, leading: 0.68em, item: 0.5em),
  (size: 10pt, margin-x: 0.55in, margin-y: 0.42in, gap: 1.2em, leading: 0.6em, item: 0.42em),
  (size: 9.7pt, margin-x: 0.52in, margin-y: 0.4in, gap: 1em, leading: 0.54em, item: 0.34em),
  (size: 9.4pt, margin-x: 0.5in, margin-y: 0.36in, gap: 0.85em, leading: 0.48em, item: 0.28em),
  (size: 9.1pt, margin-x: 0.45in, margin-y: 0.32in, gap: 0.7em, leading: 0.44em, item: 0.24em),
).at(data.density)

#set document(title: data.title, author: data.header.name)
#set page(paper: data.paper, margin: (x: dense.margin-x, y: dense.margin-y))
#set text(font: "XCharter", size: dense.size, lang: "en", hyphenate: false)
#set par(leading: dense.leading, spacing: dense.leading, justify: false)
#set list(marker: [•], indent: 0.35em, body-indent: 0.55em, spacing: dense.item)
#show link: set text(fill: linkblue)

// Runs of text from renderer.rich(): {t, url, bold}.
#let run(r) = {
  let body = if r.url != none { link(r.url, r.t) } else { r.t }
  if r.bold { strong(body) } else { body }
}
#let rich(runs) = runs.map(run).join()

#let bar = text(fill: muted)[#h(0.35em)|#h(0.35em)]

#let section(name, note) = {
  block(
    width: 100%,
    above: dense.gap,
    below: 0.55em,
    inset: (bottom: 0.2em),
    stroke: (bottom: 0.6pt + accent),
    {
      text(size: dense.size + 1.2pt, weight: "bold", fill: accent, tracking: 0.04em, upper(name))
      if note != "" {
        h(1fr)
        text(style: "italic", size: dense.size - 0.6pt, note)
      }
    },
  )
}

// A bold line with something on the right, then an optional italic line.
// `first`: the section's first entry sits close under the heading's rule.
#let heading-row(main, aside, sub, first: false) = block(
  above: if first { 0.55em } else { dense.gap * 0.6 },
  below: dense.item,
  breakable: false,
  {
  grid(columns: (1fr, auto), column-gutter: 1em, main, align(right, aside))
  if sub.len() > 0 {
    v(dense.leading, weak: true)
    text(style: "italic", sub.join(bar))
  }
  },
)

#let links-row(links) = links.map(l => link(l.url, l.label)).join(bar)

#let bullets(items) = if items.len() > 0 { list(..items.map(rich)) }

// ---- Header ----
#align(center, {
  block(below: 0.7em, text(size: 2.1 * dense.size, weight: "bold", fill: accent, data.header.name))
  set text(size: calc.min(dense.size - 0.4pt, 9.6pt))
  for line in data.header.lines {
    block(above: 0.35em, below: 0.35em, line.map(i => if i.url != none { link(i.url, i.text) } else { i.text }).join(bar))
  }
})

// ---- Education ----
#if data.education.len() > 0 {
  section("Education", "")
  for (i, e) in data.education.enumerate() {
    heading-row(strong(e.school), e.dates, e.sub, first: i == 0)
  }
}

// ---- Experience ----
#if data.experience.len() > 0 {
  section("Experience", "")
  for (i, x) in data.experience.enumerate() {
    heading-row(strong(x.org), x.dates, x.sub, first: i == 0)
    bullets(x.bullets)
  }
}

// ---- Other sections (open source, publications, leadership, …) ----
#for s in data.other {
  section(s.heading, s.note)
  let lines = s.items.filter(o => o.line != none)
  if lines.len() > 0 { list(..lines.map(o => rich(o.line))) }
  for (i, o) in s.items.filter(o => o.line == none).enumerate() {
    heading-row(
      {
        strong(o.name)
        if o.links.len() > 0 { bar; links-row(o.links) }
      },
      o.dates,
      o.sub,
      first: i == 0 and lines.len() == 0,
    )
    bullets(o.bullets)
  }
}

// ---- Achievements ----
#if data.achievements.len() > 0 {
  section("Achievements", "")
  list(..data.achievements.map(rich))
}

// ---- Projects ----
#if data.projects.len() > 0 {
  section("Projects", "")
  for (i, p) in data.projects.enumerate() {
    heading-row(
      {
        strong(p.name)
        if p.tech != "" { bar; emph(p.tech) }
        if p.links.len() > 0 { bar; links-row(p.links) }
      },
      p.dates,
      (),
      first: i == 0,
    )
    bullets(p.bullets)
  }
}

// ---- Skills ----
#if data.skills.len() > 0 {
  section(data.skills_heading, "")
  for line in data.skills {
    block(above: dense.item, below: dense.item, if line.label != "" [#strong(line.label + ":") #rich(line.runs)] else [#rich(line.runs)])
  }
}
