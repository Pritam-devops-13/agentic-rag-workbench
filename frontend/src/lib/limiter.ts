/** Runs asynchronous tasks with at most `max` of them in flight; the others wait their turn, first come first served. */
export function createLimiter(max: number) {
  let running = 0;
  const waiting: Array<() => void> = [];

  const next = () => {
    if (running >= max) return;
    const start = waiting.shift();
    if (start) start();
  };

  return function run<T>(task: () => Promise<T>): Promise<T> {
    return new Promise<T>((resolve, reject) => {
      const start = () => {
        running += 1;
        task().then(resolve, reject).finally(() => {
          running -= 1;
          next();
        });
      };
      waiting.push(start);
      next();
    });
  };
}
