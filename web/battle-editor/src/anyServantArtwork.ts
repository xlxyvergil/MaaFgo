import {artworkColor} from './npCardRequest';

export const ANY_SERVANT_LABEL='任意从者';
export const CARD_ART_WIDTH=226;
export const CARD_ART_HEIGHT=246;

const faceArt={
 JP:{
  buster:new URL('./assets/any-servant/jp-buster.png',import.meta.url).href,
  arts:new URL('./assets/any-servant/jp-arts.png',import.meta.url).href,
  quick:new URL('./assets/any-servant/jp-quick.png',import.meta.url).href,
 },
 CN:{
  buster:new URL('./assets/any-servant/cn-buster.png',import.meta.url).href,
  arts:new URL('./assets/any-servant/cn-arts.png',import.meta.url).href,
  quick:new URL('./assets/any-servant/cn-quick.png',import.meta.url).href,
 },
};
const npArt=new URL('./assets/any-servant/np.png',import.meta.url).href;
const artworkUrls=new Set([...Object.values(faceArt.JP),...Object.values(faceArt.CN),npArt]);

export function anyServantArtworkUrl(kind:'np'|'face',region:string,color?:unknown):string|null {
 if(kind==='np')return npArt;
 const faceColor=artworkColor(color);
 return faceColor?faceArt[region==='CN'?'CN':'JP'][faceColor]:null;
}

export function isAnyServantArtworkUrl(url:string):boolean {
 return artworkUrls.has(url);
}
