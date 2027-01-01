# Skills

A skill is a Markdown file of guidance you add to a factory role: how your team designs screens, what a security
review must check, which conventions a backend follows. Skills are project-owned and not distributed (this folder is
gitignored except this README and `examples/`).

1. Write `skills/<name>.md` (or copy one from `examples/` and adapt it). Plain instructions, no secrets.
2. Assign it in `factory.local.yaml`:

   ```yaml
   skills:
     frontend-developer: [design]
     qa: [security]
     reviewer: [security, examples/security]
   ```

3. `python -m factory doctor` lists the assignments and refuses unknown roles or missing files.

Each new run stores a copy of its roles' skills, so editing a skill later changes new runs only. The skill text goes
into that role's context package under "Skills". It is guidance: it never widens a role's permissions, and the rules
in the package (own worktree only, evidence, protected paths) still win. Agents may not change this folder; a stage
that does fails.
