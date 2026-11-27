"""HTML tag chips, editing form and fragment swap targets."""

from html import escape

from siftd.output._id_format import short_id


def render_tag_section(
    conv_id: str,
    tags: list[str] | list[tuple[str, str]],
    *,
    interactive: bool = True,
    tag_action_url: str = "",
    tag_suggest_url: str = "",
    entity_type: str = "conversation",
    section_class: str = "tag-section",
) -> str:
    """Render the tag section for a conversation header or a folio element.

    When interactive=True, tags get × remove buttons and a + add input.
    The section has a stable ID for htmx fragment swaps.
    Route URLs are passed via parameters — formatters must not hardcode routes.

    ``entity_type`` rides the form so one ``POST /tag`` route serves both the
    conversation section and per-element sections (``prompt``/``response``/…);
    it defaults to ``conversation`` so existing callers are unchanged.
    ``section_class`` lets element sections opt into the hover-reveal treatment
    (``tag-section tag-section--elem``) without a second renderer.

    ``tags`` may be bare names (kind = the section ``entity_type``) or
    ``(name, kind)`` pairs. A prompt section unions its ``exchange`` tags, so a
    chip's kind can differ from the section default; each chip's remove posts its
    OWN kind — the wire says what the user clicked — while the add form always
    creates tags at the section's ``entity_type``. Removes ALSO post
    ``section_type`` (the section's kind) so the route re-renders the fragment as
    THIS section: without it, removing an exchange chip from a prompt section
    would return an exchange-only fragment — dropping the still-present prompt
    chips and flipping the add form to create exchange tags.
    """
    section_id = f"tags-{short_id(conv_id)}"
    parts = [f'<div class="{escape(section_class)}" id="{escape(section_id)}">']

    for tag in tags:
        name, kind = tag if isinstance(tag, tuple) else (tag, entity_type)
        if interactive and tag_action_url:
            import json as _json
            vals = _json.dumps(
                {"action": "remove", "id": conv_id, "tag": name,
                 "entity_type": kind, "section_type": entity_type}
            )
            parts.append(
                f'<span class="tag interactive">{escape(name)}'
                f'<button class="tag-remove"'
                f' hx-post="{escape(tag_action_url)}"'
                f' hx-vals="{escape(vals)}"'
                f' hx-target="#{escape(section_id)}" hx-swap="outerHTML"'
                f' title="Remove tag">\xd7</button>'
                f'</span>'
            )
        else:
            parts.append(f'<span class="tag">{escape(name)}</span>')

    if interactive and tag_action_url:
        input_id = f"tag-input-{short_id(conv_id)}"
        list_id = f"tag-suggest-{short_id(conv_id)}"
        parts.append(
            f'<form class="tag-add" hx-post="{escape(tag_action_url)}"'
            f' hx-target="#{escape(section_id)}"'
            f' hx-swap="outerHTML">'
            f'<input type="hidden" name="action" value="apply">'
            f'<input type="hidden" name="id" value="{escape(conv_id)}">'
            f'<input type="hidden" name="entity_type" value="{escape(entity_type)}">'
            f'<input type="text" name="tag" id="{escape(input_id)}"'
            f' list="{escape(list_id)}" class="tag-input"'
            f' placeholder="add tag\u2026"'
            f' autocomplete="off"'
            f' hx-get="{escape(tag_suggest_url)}"'
            # `input` (not keyup[key!='Enter']): fires only on value change, so
            # Enter never refires the suggest fetch — and htmx event filters
            # compile via new Function, which the CSP's missing 'unsafe-eval'
            # blocks (see tests/architecture/test_csp_fitness.py).
            f' hx-trigger="focus, input changed delay:200ms"'
            f' hx-target="#{escape(list_id)}" hx-swap="innerHTML"'
            f' hx-include="this">'
            f'<datalist id="{escape(list_id)}"></datalist>'
            f'</form>'
        )

    parts.append('</div>')
    return "\n".join(parts)
