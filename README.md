# starpilot-bt-vis: StarPilot CarPlay overlays

A ZeroG plugin for StarPilot that streams the planned path, lane lines, nearby cars, position and the lane the car is in from a comma to its paired phones over encrypted Bluetooth, for drawing on the Mapbox map in the StarPilot BT CarPlay app.

There is no code here yet. [PLAN.md](PLAN.md) is the full specification, written so an agent can implement it. It starts with the packet format and the plugin, then covers the replay tools and the iPhone app changes. Section 9 lists what changed from the first version, and section 8 lists the open decisions.

The plan was checked against three minutes of one real drive, a simulated highway drive and the public source code. Nothing has been run on a comma, an iPhone or CarPlay yet.

Keep real drive logs, anything converted from them and Mapbox tokens out of this repository. They contain locations, device IDs or keys.
