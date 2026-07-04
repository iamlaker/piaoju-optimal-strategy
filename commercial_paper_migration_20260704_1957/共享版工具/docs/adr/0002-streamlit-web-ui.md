# Streamlit Web 图形界面

票据买卖智能体需要图形界面来配置参数、展示利率曲线和到期分布、浏览优化结果。用户要求界面美观，技术栈与 Python 数据科学生态兼容。

**我们选择 Streamlit 作为前端框架**。原因：纯 Python 编写、与 pandas/matplotlib 无缝集成、内置图表和数据表组件、开发效率高、部署简单。备选方案 PyQt/Tkinter 在美观度和开发效率上不如 Streamlit。Streamlit 的 UI 自由度有限，但对于本系统的数据展示和参数配置需求完全足够，可通过自定义 CSS 美化。
