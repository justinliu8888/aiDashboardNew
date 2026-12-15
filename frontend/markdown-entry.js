import {micromark} from 'micromark';
import {gfm,gfmHtml} from 'micromark-extension-gfm';
export function render(source){
 return micromark(source,{extensions:[gfm()],htmlExtensions:[gfmHtml()],allowDangerousHtml:false,allowDangerousProtocol:false});
}
