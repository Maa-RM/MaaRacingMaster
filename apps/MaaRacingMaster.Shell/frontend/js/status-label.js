/* 底栏 / PEEP 标题栏的「当前 X」文案（两个窗口同源，不各写一遍）。
 *
 * 只取两样东西：模块自报的阶段名，与运行项名（模块或内置步骤的 NAME）。
 * **不取调试流归属**：debug_stage 是导航图此刻在试的节点（如
 * startup.popup.close_x），含义是「正在匹配哪个控件」——排障用的内部细节，
 * 界面上读不出东西。它仍在 PEEP 画面底带与调试索引 index.jsonl 里，没丢。
 *
 * 阶段为空时必须回落到运行项名；activeLabel 只负责取标签，「停止中 / 运行中 / 空闲」
 * 三态由 runPhase 判定：停止请求已置位（后端 stopping 或前端刚点击的本地标记）优先于
 * 运行项标签——运行项名要到收尾完才清空，先判标签会让「停止中」永远轮不到。
 */
(function () {
  'use strict';

  function activeLabel(status) {
    if (!status) return '';
    if (status.current_stage) return String(status.current_stage);
    var run = status.queue_run;
    if (run && run.current_name) return String(run.current_name);
    return '';
  }

  // 三态闭集：'stopping' | 'running' | 'idle'。localStopping 是前端点停止后的乐观即时态，
  // 用于抹平 RPC 在途与下一次轮询之间的窗口；轮次完全退出（idle）后由调用方清掉。
  function runPhase(status, localStopping) {
    if (!status) return 'idle';
    var active = !!(status.is_running || status.worker_active || status.queue_run);
    if (active && (status.stopping || localStopping)) return 'stopping';
    if (active) return 'running';
    return 'idle';
  }

  var api = { activeLabel: activeLabel, runPhase: runPhase };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.MaaRMStatusLabel = api;
})();
