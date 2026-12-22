import { expect } from "vitest";
import { fireEvent, screen } from "@testing-library/react";

export const { getByTestId, findByTestId, queryByTestId } = screen;

export const getButton = (name: string | RegExp) => screen.getByRole("button", { name });
export const findButton = (name: string | RegExp) => screen.findByRole("button", { name });
export const clickButton = (name: string | RegExp) => fireEvent.click(getButton(name));
export const clickByTestId = (id: string) => fireEvent.click(getByTestId(id));
export const changeField = (label: string | RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });

export const expectText = (text: string | RegExp) =>
  expect(screen.getByText(text)).toBeInTheDocument();
export const expectVisibleText = (text: string | RegExp) =>
  expect(screen.getByText(text)).toBeVisible();
export const expectNoText = (text: string | RegExp) =>
  expect(screen.queryByText(text)).not.toBeInTheDocument();
export const expectTestId = (id: string) =>
  expect(getByTestId(id)).toBeInTheDocument();
export const expectContent = (id: string, content: string | RegExp) =>
  expect(getByTestId(id)).toHaveTextContent(content);
export const expectNoTestId = (id: string) =>
  expect(queryByTestId(id)).toBeNull();
export const expectButton = (name: string | RegExp) =>
  expect(getButton(name)).toBeInTheDocument();
export const expectDisabledButton = (name: string | RegExp) =>
  expect(getButton(name)).toBeDisabled();
export const expectFieldValue = (label: string | RegExp, value: string) =>
  expect(screen.getByLabelText(label)).toHaveValue(value);
