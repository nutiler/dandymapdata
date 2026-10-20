# DandyMapData development instructions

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
