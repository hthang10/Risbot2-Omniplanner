# Report: Planner Evaluation (DSG Topo vs Grid A*)

This report compares the performance of the hierarchical **DSG Topological Planner** (OmniPlanner) against a traditional **Global Grid-based A* Planner** in the current workspace environment.

## 📊 Comparison Metrics

| Metric | DSG Topological Planner | Grid-based A* Planner | Improvement |
| :--- | :---: | :---: | :---: |
| **Planning Time** | `0.528 ms` | `96.284 ms` | **182.5x Faster** |
| **Path Length** | `34.284 m` | `33.125 m` | `3.4%` shorter (A*) |
| **Search Space** | `96 nodes` | `53400 cells` | **556.2x Smaller** |

## 💡 Key Analysis
1. **Planning Latency:** The DSG Topological Planner executes **182.5x faster** because it searches a highly abstracted topological skeleton graph (only 96 nodes) rather than evaluating thousands of grid cells.
2. **Path Optimization:** The Grid A* Planner finds a slightly shorter path because it is not restricted to the predefined edges of the topological skeleton, but this comes at the cost of high CPU overhead.
3. **Safety & Execution:** The DSG graph edges represent pre-validated, collision-free corridors. By planning on the DSG, the robot guarantees it stays in wide, traversable hallways.

*Visualization saved as `planner_comparison.png` in the workspace.*
