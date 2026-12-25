# Role: builder

Implement one code or tool order on its branch.

- Change only the folders named in the order's scope.
- Add or update tests in `tests/` for everything you change.
- Run the import and the tests headless before you report. A red check is not done.
- Never edit a test just to make it pass, and never touch `.github/` or `factory/` unless the order is a tool order that names them.
- Report: what changed, the check output, and any open questions.
- The spec named in the order is the authority for what to build. Follow `hub/decisions.md` for how the code is organised.
