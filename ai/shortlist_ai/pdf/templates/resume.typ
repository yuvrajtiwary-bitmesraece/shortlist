// Resume template (spec 3.7). The data arrives as JSON in sys.inputs.data (see
// pdf/renderer.py). Every value is a string, a list or none, and Typst inserts strings
// as plain text: a "#" or "*" in a bullet prints as itself, it's never markup.
//
// One column, no tables, columns or icons, so applicant tracking systems read it top
// to bottom. The font is embedded in the typst package; system fonts are ignored.
#let data = json(bytes(sys.inputs.data))

#set document(title: data.title, author: data.header.name)
#set page(paper: data.paper, margin: (x: 0.55in, y: 0.5in))
#set text(font: "Libertinus Serif", size: 10.5pt, lang: "en", hyphenate: false)
#set par(leading: 0.5em, spacing: 0.5em)
#set list(marker: [•], indent: 0.2em, body-indent: 0.5em, spacing: 0.42em)
#show link: set text(fill: rgb("#1d3f8f"))

#let section(name) = {
  v(0.6em)
  block(
    width: 100%,
    below: 0.55em,
    inset: (bottom: 0.25em),
    stroke: (bottom: 0.5pt),
    text(size: 11pt, weight: "bold", tracking: 0.05em, upper(name)),
  )
}

#let row(left, right) = block(below: 0.4em, breakable: false, [#left #h(1fr) #right])

#let contact(item) = if item.url != none { link(item.url, item.text) } else { item.text }

#align(center, {
  block(below: 0.45em, text(size: 17pt, weight: "bold", data.header.name))
  data.header.contact.map(contact).join([#h(0.35em)·#h(0.35em)])
})

#if data.education.len() > 0 {
  section("Education")
  for e in data.education {
    row(strong(e.school), e.dates)
    if e.detail != "" { block(below: 0.55em, e.detail) }
  }
}

#if data.experience.len() > 0 {
  section("Experience")
  for x in data.experience {
    row({ strong(x.title); if x.org != "" [, #x.org] }, x.when)
    if x.bullets.len() > 0 { list(..x.bullets.map(b => [#b])) }
    v(0.2em)
  }
}

#if data.projects.len() > 0 {
  section("Projects")
  for p in data.projects {
    row(
      { strong(p.name); if p.tech != "" [ | #emph(p.tech)] },
      if p.links.len() > 0 { p.links.map(l => link(l.url, l.text)).join([ · ]) } else [],
    )
    if p.bullets.len() > 0 { list(..p.bullets.map(b => [#b])) }
    v(0.2em)
  }
}

#for s in data.other {
  section(s.heading)
  for o in s.items {
    row(
      { strong(o.title); if o.org != "" [, #o.org] },
      {
        o.links.map(l => link(l.url, l.text)).join([ · ])
        if o.links.len() > 0 and o.when != "" [ · ]
        o.when
      },
    )
    if o.bullets.len() > 0 { list(..o.bullets.map(b => [#b])) }
    v(0.2em)
  }
}

#if data.skills != "" {
  section("Skills")
  block(data.skills)
}

#if data.achievements.len() > 0 {
  section("Achievements")
  list(..data.achievements.map(a => [#a]))
}
