# DandyMapData development instructions

Follow [DandyStyle's Community Thanks convention](../Tools/DandyStyle/README.md#community-thanks)
in the current README and future data-pack documentation. Include approved suite
acknowledgements with accurate addon qualifiers and retain original artwork,
tool and license credits. Data-only packages keep their thanks in documentation.
Preserve previously accepted artifacts and versioned release notes.

## Current game folder (October 30, 2026)

The active client root is `C:/Program Files (x86)/World of Warcraft/_forever_`.
Use its `Interface/AddOns` for future explicitly authorized installations and its
`WTF/Account` for requested saved-data reads. `_classic_beta_` is retired; never
fall back to it or recreate it. Existing release/Dev identities, overlays,
settings and canonical source stay separate. Historical verification paths remain
as recorded. This path update authorizes no deployment, settings apply, version
change, package, upload or Git push; live acceptance remains unavailable.


Preserve [the addon-list title standard](../Tools/AddonBranding/README.md):
green `Dandy`, yellow `Map`, uncolored remaining title using WoW's native
enabled/disabled text color. Keep the Peacebloom icon and update the active TOC
templates together when changing the display title.

The canonical TOC and all active data-pack templates use
`## Category: Dandy Suite` and `## Group: DandyMap`. Nest Local Textures beneath
the DandyMap core, alongside Research Sources. Keep that display parent for both
release and Dev consumers; grouping does not change the data addon's dependencies.

Read [the workspace instructions](../WORKSPACE.md) and
[the suite chat standard](../Tools/DandyChat/README.md).

DandyMapData is a data-only addon and emits no runtime chat messages. Keep its
data packages free of notice code or a chat-helper dependency. Any runtime
status or warning about its data belongs in the consuming Dandy addon and uses
that addon's existing `ns.ChatMessage(message, options)` helper and approved
suite formatting, deduplication, tooltips and command links.
