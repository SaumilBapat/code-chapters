export const productName = 'Code Chapters';

export function BrandMark({className = 'bk-mark'}: {className?: string}) {
  return <img className={className} src="/assets/code-chapters-indigo.svg" width={38} height={42} alt=""/>;
}
