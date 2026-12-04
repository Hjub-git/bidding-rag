const path = require('path')

// Vue CLI 配置
// 生产关闭 SourceMap 防止泄露源码并减小镜像体积；开发期 /api 代理到后端 8080。
// 通过 copy-webpack-plugin 将 pdfjs-dist 的 legacy worker 与中文 CMap 静态资源复制到 /pdfjs/，
// 保障 PDF 原文页渲染与 bbox 坐标高亮离线可用且兼容 Webpack 5。
module.exports = {
  productionSourceMap: false,
  configureWebpack: {
    resolve: {
      fallback: {
        fs: false,
        path: false
      }
    }
  },
  chainWebpack: config => {
    config.plugin('copy').tap(args => {
      const cfg = args[0] || {}
      cfg.patterns = cfg.patterns || []
      cfg.patterns.push(
        {
          from: path.resolve(__dirname, 'node_modules/pdfjs-dist/legacy/build/pdf.worker.min.js'),
          to: 'pdfjs/pdf.worker.min.js',
          toType: 'file'
        },
        {
          from: path.resolve(__dirname, 'node_modules/pdfjs-dist/cmaps'),
          to: 'pdfjs/cmaps',
          toType: 'dir'
        }
      )
      args[0] = cfg
      return args
    })
  },
  devServer: {
    port: 8081,
    proxy: {
      '/api': {
        target: 'http://localhost:8080',
        changeOrigin: true
      }
    }
  }
}
