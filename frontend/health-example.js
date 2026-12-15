'use strict';
function deviceHealthExampleComponent(){return {
  "id": "device-health-card",
  "title": "设备健康度",
  "type": "custom",
  "showTitle": false,
  "layout": {
    "x": 0,
    "y": 0,
    "w": 1,
    "h": 1
  },
  "custom": {
    "grid": {
      "columns": 12,
      "rows": 1,
      "gap": 0
    },
    "padding": 0,
    "overflow": "clip",
    "items": [
      {
        "id": "health-bars",
        "title": "健康度条形图",
        "type": "bar-horizontal",
        "showTitle": false,
        "layout": {
          "x": 0,
          "y": 0,
          "w": 12,
          "h": 1
        },
        "options": {
          "animation": false,
          "textStyle": {
            "fontFamily": "Microsoft YaHei, sans-serif"
          },
          "tooltip": {
            "show": false
          },
          "grid": {
            "left": 48,
            "right": 30,
            "top": 50,
            "bottom": 18
          },
          "xAxis": {
            "type": "value",
            "min": 0,
            "max": 100,
            "splitNumber": 2,
            "axisLine": {
              "show": false
            },
            "axisTick": {
              "show": false
            },
            "axisLabel": {
              "color": "#8b9ed8",
              "fontSize": 9
            },
            "splitLine": {
              "lineStyle": {
                "color": "#2a417a",
                "type": "dashed"
              }
            }
          },
          "yAxis": {
            "type": "category",
            "inverse": true,
            "data": [
              "冷水机组",
              "水泵",
              "风机"
            ],
            "axisLine": {
              "show": false
            },
            "axisTick": {
              "show": false
            },
            "axisLabel": {
              "color": "#c5d4fb",
              "fontSize": 10,
              "margin": 6
            }
          },
          "graphic": [
            {
              "id": "health-title-image",
              "type": "image",
              "left": "center",
              "top": 0,
              "z": 10,
              "silent": true,
              "style": {
                "image": "assets/device-health-title-background.png",
                "width": 160,
                "height": 40
              }
            },
            {
              "id": "health-title-text",
              "type": "text",
              "left": "center",
              "top": 13,
              "z": 11,
              "silent": true,
              "style": {
                "text": "设备健康度",
                "fill": "#173d54",
                "font": "bold 14px \"Microsoft YaHei\", sans-serif"
              }
            }
          ],
          "series": [
            {
              "name": "健康度",
              "type": "bar",
              "barMaxWidth": 10,
              "showBackground": true,
              "backgroundStyle": {
                "color": "#22366c",
                "borderRadius": 3
              },
              "itemStyle": {
                "borderRadius": [
                  0,
                  3,
                  3,
                  0
                ]
              },
              "label": {
                "show": true,
                "position": "right",
                "formatter": "{c}%",
                "color": "#e6f3ff",
                "fontSize": 10,
                "distance": 4
              },
              "data": [
                {
                  "value": 96,
                  "itemStyle": {
                    "color": "#39d7af"
                  }
                },
                {
                  "value": 91,
                  "itemStyle": {
                    "color": "#48c3ec"
                  }
                },
                {
                  "value": 84,
                  "itemStyle": {
                    "color": "#67a3ff"
                  }
                }
              ]
            }
          ]
        }
      }
    ]
  }
};}
function ensureDeviceHealthExampleReport(){
 const id='EXAMPLE-DEVICE-HEALTH',name='设备健康度组件示例';
 let record=state.policies.find(p=>p.id===id),updated=false;
 if(!record){record={id,code:'example_device_health',name,description:'1×1 自定义组件：图片标题背景、居中文字与条形图',trigger:'手动',version:'v1 / 草稿',status:'草稿',result:'--',grid:{preset:'3x3',columns:3,rows:3}};state.policies.push(record);updated=true;}
 state.designs||={};
 if(!state.designs[id]&&state.activeReportId!==id){
  const t={title:name,accent:'#4272ff',grid:{preset:'3x3',columns:3,rows:3},sections:[deviceHealthExampleComponent()]};
  state.designs[id]={template:t,version:1,versions:[{version:1,template:clone(t),summary:'创建图片标题与条形图的 1×1 示例',time:'初始版本'}],confirmed:false,designStep:4,messages:[{role:'agent',text:'已生成设备健康度示例：组件占一格，隐藏外层标题，顶部为图片背景和居中文字，下方为条形图。数值仅为展示样例。',meta:'模板 v1 · 等待反馈'}]};updated=true;
 }
 return updated;
}
