/** Is a scrolling list at its bottom (or close enough that the person is reading the newest text)? While it is, a growing
 *  answer should be followed; once they scroll up to read something earlier, it must stop pulling them back down. */
export function isNearBottom(list: { scrollTop: number; clientHeight: number; scrollHeight: number }, slack = 80): boolean {
  return list.scrollHeight - list.scrollTop - list.clientHeight <= slack;
}
