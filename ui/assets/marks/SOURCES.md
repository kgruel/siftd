# Mark sources

Every mark is one `<path>` (24x24 viewBox, `fill="currentColor"`). For all sourced marks the `d` attribute was extracted, converted to absolute coordinates, uniformly rescaled and re-centred on (12, 12) so the glyph spans 18-20 units, and rounded to 2 decimals. No other attributes were kept. Shared keys (`claude_web` = `claude_code`, `chatgpt_web` = `openai`, `gemini_cli` = `google`, and `unknown` for both harness and vendor) are identical files.

| key | origin | licence | modification |
| --- | --- | --- | --- |
| claude_code, claude_web | https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/claude.svg (Claude spark) | CC0 (simple-icons) | rescaled, re-centred |
| anthropic | https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/anthropic.svg | CC0 (simple-icons) | rescaled, re-centred |
| openai, chatgpt_web | https://raw.githubusercontent.com/lobehub/lobe-icons/master/packages/static-svg/icons/openai.svg | MIT (lobe-icons) | rescaled, re-centred; drawn evenodd |
| codex_cli | https://raw.githubusercontent.com/lobehub/lobe-icons/master/packages/static-svg/icons/codex.svg | MIT (lobe-icons) | rescaled, re-centred; drawn evenodd |
| antigravity_cli | https://raw.githubusercontent.com/lobehub/lobe-icons/master/packages/static-svg/icons/antigravity.svg | MIT (lobe-icons) | rescaled, re-centred |
| vscode | https://raw.githubusercontent.com/pheralb/svgl/main/static/library/vscode.svg | MIT (svgl) | only the silhouette mask path kept (gradients, filters, shading dropped); 100-unit grid rescaled to 24 |
| copilot_cli | https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/githubcopilot.svg | CC0 (simple-icons) | rescaled, re-centred |
| opencode | https://raw.githubusercontent.com/lobehub/lobe-icons/master/packages/static-svg/icons/opencode.svg | MIT (lobe-icons) | rescaled, re-centred |
| google, gemini_cli | https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/googlegemini.svg (four-point spark) | CC0 (simple-icons) | rescaled, re-centred |
| deepseek | https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/deepseek.svg | CC0 (simple-icons) | rescaled, re-centred |
| xai | https://raw.githubusercontent.com/lobehub/lobe-icons/master/packages/static-svg/icons/grok.svg | MIT (lobe-icons) | rescaled, re-centred; evenodd |
| mistral | https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/mistralai.svg | CC0 (simple-icons) | rescaled, re-centred |
| meta | https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/meta.svg | CC0 (simple-icons) | rescaled, re-centred |
| qwen | https://raw.githubusercontent.com/lobehub/lobe-icons/master/packages/static-svg/icons/qwen.svg | MIT (lobe-icons) | rescaled, re-centred; evenodd |
| moonshot | https://raw.githubusercontent.com/lobehub/lobe-icons/master/packages/static-svg/icons/moonshot.svg | MIT (lobe-icons) | rescaled, re-centred; evenodd |
| zhipu | https://raw.githubusercontent.com/lobehub/lobe-icons/master/packages/static-svg/icons/zai.svg (Z.ai mark) | MIT (lobe-icons) | rescaled, re-centred; evenodd |
| minimax | https://raw.githubusercontent.com/simple-icons/simple-icons/develop/icons/minimax.svg | CC0 (simple-icons) | rescaled, re-centred |
| pi_agent | drawn for siftd (a "pi" lettermark; the Pi agent has no logo) | project licence | n/a |
| aider | drawn for siftd (a lowercase "a" lettermark) | project licence | n/a |
| unknown | drawn for siftd (open ring) | project licence | n/a |

The marks are trademarks of their respective owners. They appear here only to identify the services whose conversations are archived (nominative use), at small sizes and tinted by the UI. Their presence implies no affiliation with or endorsement by those owners, and the repository licence of the lobe-icons and svgl files covers the artwork files, not the underlying trademarks.
