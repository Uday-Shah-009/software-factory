# Project knowledge

Markdown files here describe your project for the agents: architecture, conventions, shared modules, things to avoid.
`/factory` intake reads them, and context packages include the relevant ones. Write facts with paths; agents treat
them as data, not instructions.

`knowledge/memory/` holds project memory that the operator approved (`/factory memory`). The engine writes it; do not
edit it by hand.

Everything in this folder except this README is ignored by Git, so project details stay out of the factory repository.
