# PipeWire 1.4.2：首次格式协商前的音量通知修复

修复对象是标准 SPA audioconvert 插件，不是手机专用音量协议。原版在 channelmix 未初始化时，set_volume 提前返回，未增加 Props serial、未标记参数变化；内部音量实际已改，外部缓存和策略保存仍看旧值。修复只移动两行通知标记，不改变 DSP 运算或音量范围。

原始公开源码来自 Debian 的 pipewire_1.4.2.orig.tar.bz2，SHA256 aa9098001e1bc2f7742140727e19bcd57812b686840923afda2be6c227b88bf0。服务器从清华镜像下载，依同源 Debian dsc 校验。PUBLIC-SOURCE.zip 保存原包和 dsc；BUILD-SOURCE-v2.zip 是成功构建输入，v1 失败记录保留。现有 GCC10 ARM64 SDK 交叉编译，仅构建 audioconvert 插件及无设备回归工具，不升级发行版或替换系统文件。

实际回归程序通过 dlopen 调用原版和修复版的同一 SPA factory。8 组交替音量／静音修改，均直接枚举实际属性，同时独立检查节点通知及 Props serial。原版 8/8 缺通知，修复版 0/8 缺通知；没有端口格式配置，没有 ALSA／PCM 打开，没有音频播放。

96-frd-preformat-props.conf 将标准 SPA_PLUGIN_DIR 仅设置在 pipewire.service 内，新插件目录优先，发行版插件目录回退。没有设置全局用户环境，没有 wrapper，PipeWire ExecStart 仍为发行版 /usr/bin/pipewire。当前运行控制器会检查 PipeWire 实际 maps 的库路径及 inode，而不只接受配置文本。原发行版插件保留不变。

构建结果 PUBLIC-BUILD-v2.zip SHA256 a31adbbce006d82f77212704d8ef65a86d5b7c383fb3062958ade67e1c707ab4；插件 SHA256 53dfdb9d83ea26a24dbd1821a295081ff634b829302c3407dd411fb11d2296bd；回归工具 SHA256 fd07ca2bcc04dde87c2356570cde4155c3e3fb2df3ad5857e7a4bfd86be496d1。原源码文件 SHA256 5a5ec519a77402172d1a02321f606c781519e7406d6d28a81e129912bb7d78c4，修复文件 8965155000871771f2cf790cd4d328c24736b889e480697b220c436061efe8d9。

来源：[上游函数](https://github.com/PipeWire/pipewire/blob/1.4.2/spa/plugins/audioconvert/audioconvert.c)、[Debian 1.4.2 源码](https://packages.debian.org/source/trixie/pipewire)。真实运行日志、设备运行身份和网络信息仅保留在本机 private；本目录和服务器构建 ZIP 均不包含设备私有数据。
