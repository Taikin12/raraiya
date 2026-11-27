# Workspace example

Three projects under one `mi.workspace.toml`, to show the ecosystem layer.

```bash
cd examples/workspace
mi workspace                 # list members and whether they are configured
mi --member HER status       # talk to one project from the workspace root
mi serve                     # web UI with a project picker
```

`HER`, `permeation`, and `plating` were each produced by `mi new`. They run the
same placeholder stage; what differs is the plugin stub you would fill in. The
point is that they are separate projects that can be used alone, and one
workspace that can see all of them.

`mi new` also works from scratch:

```bash
mi new my-material --plugin my_material
cd my-material && mi run run && mi report --out note.md
```
