# BEpusdt 协议参考来源

用户指定项目：[v03413/BEpusdt](https://github.com/v03413/BEpusdt)。公开仓库标识授权为 GPL-3.0，原作者声明这是研究学习区块链的开源项目，不提供收费服务，提醒使用者注意风险与合规。

本原创商城不会捆绑或复制 BEpusdt 网关源码，而是将其作为用户可自行维护的独立服务，通过公开 HTTP API 对接。不会在默认 Docker Compose 中运行区块扫描器，也不会连接真实主网或发起链上转账。

需核对的官方协议：[API 对接](https://github.com/v03413/BEpusdt/blob/main/docs/api/api.md)、[订单回调](https://github.com/v03413/BEpusdt/blob/main/docs/notify/readme.md)、[网络类型](https://github.com/v03413/BEpusdt/blob/main/docs/trade-type.md)、[LICENSE](https://github.com/v03413/BEpusdt/blob/main/LICENSE)。适配器测试只使用本地固定样例和网络 mock，不含真实地址、私钥或有效付款凭据。
