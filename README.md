# 阿里云百炼决策模型

为 AstrBot 的 **模型提供商 → 判断** 添加百炼 `decision-model`，支持选择、是非和评分，以及同一请求里的多道题。适配器会对百炼响应中由浮点舍入产生的微小概率误差归一化。需要 AstrBot 4.29.4 或更新的 4.x，以及 Python 3.12+。

## 安装与配置

1. 在 AstrBot 插件管理中安装本仓库，或从 GitHub Release 下载 ZIP 后从文件安装。
2. 到 **模型提供商 → 判断 → 添加**，按计费类型选择模板。

   | 模板 | API Key | API Base URL | 默认提供商 ID |
   | --- | --- | --- | --- |
   | 阿里云百炼决策模型 | 业务空间的百炼 Key，也可填 `$DASHSCOPE_API_KEY` | 例如 `https://你的业务空间ID.cn-beijing.maas.aliyuncs.com/compatible-mode/v1`，地址须与业务空间和地域匹配 | `bailian_decision` |
   | 阿里云百炼 Token Plan 决策模型 | `sk-sp-` 开头的套餐 Key，也可填 `$BAILIAN_TOKEN_PLAN_API_KEY` | 默认 `https://token-plan.cn-beijing.maas.aliyuncs.com/compatible-mode/v1` | `bailian_token_plan_decision` |

3. 模型名保留 `decision-model`。启用并保存提供商，再点「测试模型」。可以在地址末尾加上 `/systemone`。
4. 把上一步实际保存的**提供商 ID**填入需要启用决策的插件的 `decision_provider_id`。消息合并、主动表情、自娱自乐、自主认知和日常调查可各自配置，也可共用一个 ID。

插件通过 AstrBot 的 `context.decision` 使用文本和结构化状态。配套插件中的含图消息继续走各自的多模态聊天路径。

百炼官方文档 [决策模型 API](https://help.aliyun.com/zh/model-studio/decision-model-api) · [Token Plan 接入决策模型](https://help.aliyun.com/zh/model-studio/token-plan-decision-model)
