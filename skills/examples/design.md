# Design (frontend)

Apply this to every screen or component you build or change.

- Reuse the project's existing components, tokens and spacing scale before writing new styles. Say in your evidence
  which existing pieces you used.
- Every interactive element is reachable and usable by keyboard, has a visible focus state and an accessible name.
  Text contrast meets WCAG AA (4.5:1 for body text).
- Handle the real states, not just the happy path: loading, empty, error and long content (wrapping, overflow).
- Layout works from 360 px wide to desktop without horizontal scrolling.
- Copy is short, in sentence case, and says what happens ("Save changes", not "Submit").
- Evidence lists each state you checked and how (test, screenshot or manual check you actually ran).
