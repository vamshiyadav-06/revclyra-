/**
 * Classes for the chat column. While a chat is empty, wider screens put the chat box in the vertical middle (as
 * ChatGPT does for the first question): the messages area above it and a spacer below it grow equally, and the
 * welcome sits directly above the box. Phones keep the chat box at the bottom. Once a message exists the messages
 * fill the column and the chat box sits at the bottom. Only classes change: the chat box stays at the same place in
 * the component tree, so it keeps focus and its state when the first question is sent.
 */
export function chatLayout(isEmptyChat: boolean) {
  return {
    column: 'flex-1 flex flex-col h-full min-h-0 min-w-0 bg-canvas relative text-ink font-sans transition-colors overflow-hidden',
    scroller: `flex-1${isEmptyChat ? ' md:min-h-fit' : ''} overflow-y-auto flex flex-col relative bg-canvas transition-colors`,
    welcome: 'flex-1 flex items-center justify-center py-6 md:items-end md:pt-6 md:pb-5',
    spacer: isEmptyChat ? 'hidden md:block md:flex-1' : 'hidden',
  };
}
