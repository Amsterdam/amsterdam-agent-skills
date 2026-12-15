# Amsterdam Agent Skills

Open-source agent skills by the Municipality of Amsterdam. Skills are knowledge modules that give AI coding assistants context-aware expertise — automatically activated when relevant to the task at hand.

Compatible with Claude Code, GitHub Copilot, and other tools that support skill/instruction files.

## Quick Install

Install skills with [`npx skills`](https://github.com/vercel-labs/skills):

```bash
# Install all skills from this repo
npx skills add amsterdam/amsterdam-agent-skills

# Install a specific skill
npx skills add amsterdam/amsterdam-agent-skills --skill amsterdam-design-system

# Install for a specific agent
npx skills add amsterdam/amsterdam-agent-skills -a github-copilot

# Preview available skills without installing
npx skills add amsterdam/amsterdam-agent-skills --list
```

## Claude Code plugin marketplace

This repo is also a Claude Code plugin marketplace named `amsterdam`. Each skill is its own plugin, so you install only what you need, and Claude Code can keep it up to date.

```bash
# Add the marketplace once
claude plugin marketplace add amsterdam/amsterdam-agent-skills

# Install the skills you need
claude plugin install amsterdam-design-system@amsterdam
claude plugin install amsterdam-stijl@amsterdam
claude plugin install developers-amsterdam@amsterdam
```

Auto-update is off by default for marketplaces that are not Anthropic's. Turn it on in `/plugin` → **Marketplaces** → `amsterdam`.

To have a project offer these skills to everyone who opens it, commit this to the project's `.claude/settings.json`:

```json
{
  "extraKnownMarketplaces": {
    "amsterdam": {
      "source": { "source": "github", "repo": "amsterdam/amsterdam-agent-skills" },
      "autoUpdate": true
    }
  },
  "enabledPlugins": {
    "amsterdam-design-system@amsterdam": true,
    "developers-amsterdam@amsterdam": true
  }
}
```

Claude Code applies it only after the developer trusts the folder.

## Manual Setup

Each skill lives in `skills/<name>/SKILL.md`. How you load them depends on your tool:

| Tool | Setup |
|------|-------|
| GitHub Copilot | Reference in `.github/copilot-instructions.md` |
| Claude Code | Symlink into `~/.claude/skills/` |

**GitHub Copilot example:**

```bash
# Copy skill files into .github/instructions/
for skill in skills/*/; do
  cp "$skill/SKILL.md" ".github/instructions/$(basename "$skill").instructions.md"
done
```

## Skills

| Skill | Description | Updated |
|-------|-------------|---------|
| [amsterdam-design-system](skills/amsterdam-design-system/) | Gemeente Amsterdam design system (ADS 4.5) — React components, `--ams-*` tokens, Grid layout, Spacious/Compact/Lo-fi modes, routing links, Tailwind v4 bridge | 2026-10-27 |
| [amsterdam-stijl](skills/amsterdam-stijl/) | Amsterdam municipality writing style — Heldere Taal (B1), Eenvoudige Taal (A2), inclusive language, tone of voice, word choice, text templates | 2026-10-27 |
| [developers-amsterdam](skills/developers-amsterdam/) | Gemeente Amsterdam engineering standards — approved tech stacks, Git workflow, testing requirements, security-by-design, uv, Docker Hardened Images, Baseline browser support, AI Act standards, EU-PL v1.2, WCAG 2.1 AA | 2026-11-19 |

## Structure

```
skills/                         # The skills themselves
├── amsterdam-design-system/    # AMS React + tokens + layout
├── amsterdam-stijl/            # Writing style, tone, language guidelines
└── developers-amsterdam/       # Engineering standards (developers.amsterdam)
```

## Adding a New Skill

1. Create `skills/my-skill/SKILL.md` with a clear description and instructions
2. Add reference files in `skills/my-skill/references/` if needed
3. Add a plugin entry for it to `.claude-plugin/marketplace.json`
4. Update this README table

## License

Licensed under the [European Union Public Licence v1.2](LICENSE) (EU-PL v1.2).
