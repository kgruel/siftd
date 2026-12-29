// What the page has asked siftd under one list. Every answer is of the archive as that list has it, so all of them are
// forgotten when another list is shown, some of them while they are on their way.

export interface Questions<T> {
  /** The answer to the question of this name: asked once, however many want it. One that failed is asked again the next time. */
  ask(name: string, ask: () => Promise<T>): Promise<T>;
  /** The answer, if it is here. */
  now(name: string): T | undefined;
  forget(): void;
}

/**
 * A question that is forgotten on its way is still answered to whoever waits for it, and to nobody else: neither when
 * it comes nor when it fails does it touch the same question asked anew. `landed` is told of each answer that is kept.
 */
export function questions<T>(landed: () => void = () => {}): Questions<T> {
  const asked = new Map<string, { answer: Promise<T>; now?: T }>();
  return {
    ask(name, ask) {
      const known = asked.get(name);
      if (known) return known.answer;
      const mine: { answer: Promise<T>; now?: T } = { answer: ask() };
      asked.set(name, mine);
      mine.answer.then(
        (said) => { mine.now = said; if (asked.get(name) === mine) landed(); },
        () => { if (asked.get(name) === mine) asked.delete(name); },
      );
      return mine.answer;
    },
    now: (name) => asked.get(name)?.now,
    forget: () => asked.clear(),
  };
}
