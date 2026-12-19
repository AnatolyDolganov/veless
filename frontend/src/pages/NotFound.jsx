import { Translate } from '../i18n';
import React from 'react';
import { Link } from 'react-router-dom';
import { Btn, Notice, PageHeader } from '../components/ui';
import { useApp } from '../store';

export default function NotFound() {
  const app = useApp();
  const home = app.access?.landing || '/profile';
  return (
    <div>
      <PageHeader title="Страница не найдена" subtitle="404" />
      <Notice kind="warn">
        Такого раздела нет или он недоступен вашей роли. Проверьте меню слева — состав пунктов
        зависит от роли (прораб, инженер ПТО, руководитель проекта, администратор).
      </Notice>
      <Link className="btn primary" to={home}>На главную</Link>
      {' '}
      <Btn kind="ghost" onClick={() => window.history.back()}><Translate id="common.back" /></Btn>
    </div>
  );
}
