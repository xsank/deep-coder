//@ts-check
"use strict";

const path = require("path");
const webpack = require("webpack");

/** @type {import('webpack').Configuration} */
const config = {
  target: "node",
  plugins: [
    new webpack.DefinePlugin({
      "process.env.WS_NO_BUFFER_UTIL": "true",
      "process.env.WS_NO_UTF_8_VALIDATE": "true",
    }),
  ],
  mode: "none",
  entry: "./src/extension.ts",
  output: {
    path: path.resolve(__dirname, "dist"),
    filename: "extension.js",
    libraryTarget: "commonjs2",
  },
  externals: {
    vscode: "commonjs vscode",
  },
  resolve: {
    extensions: [".ts", ".js"],
  },
  module: {
    rules: [
      {
        test: /\.ts$/,
        exclude: /node_modules/,
        use: [{ loader: "ts-loader" }],
      },
    ],
  },
  devtool: "nosources-source-map",
};

module.exports = config;
