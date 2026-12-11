# Generated QA modules

This directory is populated by:

```bash
.venv/bin/python qa/generate.py --output qa/modules
```

The generated `.refx`, `.mapx` and `.bblx` files are Git-ignored and must not
be committed or included in a Debian package or distribution artifact. See
`qa/README.md` for the manual QA instructions and the case matrix.

You may keep copies in a dedicated personal QA library, never in the normal
e-Sword modules folder.
