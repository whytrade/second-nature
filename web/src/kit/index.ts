// The kit: the whole interface as a handful of parts (kit.css holds all their styles).
//   Page     a title and its sections; the whole page takes dropped files
//   Section  a head (mark, name, how many, one control) and its rows
//   Row      mark · title · a few facts · one verb; a state; opens to its Sheet
//   Sheet    an opened thing: video, picture, words, details, what it asks, one or two verbs
//   Mark     a glass icon from the existing set, or a state
//   Button   the one button: primary or quiet; busy; can choose files
//   Field    one text input: a word, a number, a few lines
//   Pick     one chooser: a few side by side, many in a list
// The one overlay is lib/hud.ts + components/Hud.tsx, reached through useToast().
export { Page } from './Page'
export { Section } from './Section'
export { Row } from './Row'
export { Sheet, type Detail } from './Sheet'
export { Mark, type State } from './Mark'
export { Button, type Verb } from './Button'
export { Field } from './Field'
export { Pick, type Option } from './Pick'
export { PackView } from './PackView'
export { PackLinks } from './PackLinks'
export { default as Parts } from './Parts'
