import nextCoreWebVitals from "eslint-config-next/core-web-vitals";
import nextTypescript from "eslint-config-next/typescript";

const config = [
  ...nextCoreWebVitals,
  ...nextTypescript,
  {
    rules: {
      "no-restricted-syntax": [
        "error",
        { selector: "Literal[regex]", message: "Regular expressions are not allowed in this codebase." },
        { selector: "NewExpression[callee.name='RegExp']", message: "Regular expressions are not allowed in this codebase." },
        { selector: "CallExpression[callee.name='RegExp']", message: "Regular expressions are not allowed in this codebase." },
      ],
    },
  },
  { ignores: [".next/**", "node_modules/**", "playwright-report/**", "test-results/**", "next-env.d.ts"] },
];

export default config;
