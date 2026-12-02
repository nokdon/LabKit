# Working on LabKit

Work inside this project. The researcher specifies algorithms, designs, parameters and statistical methods. Preserve historical attempts, source evidence and original numerical observations. Execute tests in disposable project directories on a local Linux filesystem.

Read ARCHITECTURE.md, DEVELOPMENT_STATUS.md and the relevant interface document first. Assign module ownership before parallel editing. Keep the queue schema, configuration resolver, research SDK and analysis layer separate. Never traverse a parent Git repository for source capture. Keep all optional analysis and GPU dependencies off the minimal execution path.

Run the full CPU and mocked-resource suite with `python -m pytest -q`. Use a real local GPU only when authorized. Identify hardware mocks, actual hardware tests, and untested configurations separately in reports. Independently review changes to state transitions, resource allocation, output validation and statistical calculations. Record actionable findings, fixes and verification in docs and the development status.
