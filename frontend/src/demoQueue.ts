export type DemoJob = {
  id: number;
  batch: number;
  ready: number;
  duration: number;
  business: boolean;
  product: string;
  group: string;
  desktop: boolean;
  afterReview?: boolean;
};
export type DemoSlot = DemoJob & {start: number; end: number};
export const demoPreflightTime = 1800;
export const demoDataPreparationTime = 1800;

function sameGroup(a: DemoJob, b: DemoJob) {
  return a.product === b.product || Boolean(a.group && a.group === b.group);
}

export function demoWait(job: DemoJob, active: DemoSlot[], earlier: DemoJob[]) {
  const own = active.find(a => a.id === job.id);
  if (own) return {reason: "等待本单当前批次结束", blocker: own.id};
  const ahead = job.business && [...active, ...earlier].find(a => a.business && sameGroup(a, job));
  if (ahead) return {reason: ahead.product === job.product ? "等待同产品前序任务" : "等待共享执行组内的任务", blocker: ahead.id};
  const desktop = job.desktop && active.find(a => a.desktop);
  if (desktop) return {reason: "等待测试机桌面", blocker: desktop.id};
  return {reason: active.length >= 2 ? "等待空闲运行名额" : "", blocker: null};
}

// Replay the two slots at arrival and completion times so background tabs can catch up.
export function demoSchedule(jobs: DemoJob[]): DemoSlot[] {
  const pending = jobs.map(j => ({...j}));
  const slots: DemoSlot[] = [];
  let at = Math.min(...pending.map(j => j.ready));
  while (pending.length) {
    const active = slots.filter(s => s.end > at);
    const candidates = pending.filter(j => !j.afterReview && j.ready <= at)
      .sort((a,b) => a.ready-b.ready || a.id-b.id || a.batch-b.batch);
    const earlier: DemoJob[] = [];
    for (const job of candidates) {
      if (demoWait(job, active, earlier).reason) {
        earlier.push(job);
        continue;
      }
      const slot = {...job, start: at, end: at + job.duration};
      slots.push(slot);
      active.push(slot);
      pending.splice(pending.indexOf(job), 1);
      if (!job.batch && !job.business) {
        const next = pending.find(j => j.id === job.id && j.afterReview);
        if (next) {
          next.afterReview = false;
          next.ready = Math.max(next.ready, slot.end + demoPreflightTime);
        }
      }
    }
    at = Math.min(...active.map(s => s.end), ...pending.filter(j => !j.afterReview && j.ready > at).map(j => j.ready));
  }
  return slots;
}
