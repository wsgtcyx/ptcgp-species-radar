# 72 小时原文可用池

程序只读本地文件，用 Python 3.9 以上版本运行。每个输入须是一整轮配对的 report.json 和 evidence.json。两个文件须有相同的 run_id、72 小时窗口和可对得上的逐条数量。下载归档时可使用原仓库 radar-live 分支下的 radar-feed/runs/{origin_run_id}/report.json 和 radar-feed/runs/{origin_run_id}/evidence.json。若文件不完整，请重新取得该轮归档后再加入该轮。程序不访问网络。

```sh
python3 usable.py --report current/report.json --evidence current/evidence.json \
  --history 2026-12-06-113447-cloud-acceptance earlier-113447/report.json earlier-113447/evidence.json \
  --history 2026-12-06-100308-cloud-recovery earlier-100308/report.json earlier-100308/evidence.json \
  --out usable.json --audit usable-audit.json
```

仅传入实际取得并通过整档核对的来源。相同输入可反复运行，输出按原发时间和原文 ID 确定性排序。归档的直接链接可通过输出行的 origin_run_id 推导。前台应同时显示 counts.checked_this_run 与 counts.retained，counts.roots 指整个可用池。当天独立根和采集达标状态从当天 report.json 取得。若后续档案不支持某平台的永久链接结构，先扩充并测试 native_key，再将该来源纳入。

对于证据原发时间仅有区间的记录，两端均须完整落在当期 72 小时内。已经删除、撤回或认定不符合构筑标准的原作会被剔除。连接失败、只得到目录、内容待审时可保留已有手动核实的记录并显示原档 ID。相同原作存在相互矛盾的原发时间、作者或根时进入审计冲突列表；仅时间显示精度不同且精度区间有交集时允许合并。5ch 同线程下每个楼号均用单独永久链接。关键词本身无法让记录进入可用池。

无 `--as-of` 时，表示在所有传入归档均已可用之后重建的窗口。严格还原过去某一刻可见的资料，请增加带时区的 `--as-of` 参数。2026-12-06 11:36 后台运行的报告在 11:38:58（北京时间）生成，该时刻回放为 114 条，其中本轮 49 条、留存 65 条。11:34 人工触发的云端验收于 11:44:50 完成归档。三个原仓库归档齐全后可得 151 条，其中同一后台运行核读并合格的仍是 49 条。审计文件保留输入 SHA256、软失败、当期排除、冲突及各档对最终结果的贡献。目录内 verify_usable.py 可利用 actual-113637、actual-113447 和 actual-100308 三套原始归档重算本例，并检查撤回、超窗、别名、冲突和重复运行。
